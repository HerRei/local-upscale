"""A job needs room on its output's volume before it starts, and a full disk reads clearly."""

import errno
import json
import os
import shutil
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
from PIL import Image

from localsr.core import disk_space
from localsr.core.disk_space import (
    DiskFullError,
    ImageNeed,
    Volume,
    disk_full_from,
    encoded_bound,
    image_need,
    require_room,
    reserve_for,
)
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.pipeline import PipelineStage, PipelineStageError
from localsr.worker.image_job import ImageJobRunner

GB = 1_000_000_000
SYSTEM_FLOOR = (3 if sys.platform == "win32" else 8) * GB


@pytest.fixture(autouse=True)
def the_real_reserve_rule_on_a_roomy_disk(monkeypatch):
    monkeypatch.delenv("LOCALSR_DISK_RESERVE_BYTES")
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _path: shutil._ntuple_diskusage(10**15, 0, 10**15)
    )


def volume(free, total=500 * GB, system=True, device=1):
    return Volume(device=device, free=free, total=total, system=system)


# A phone photo at 4x: 12096 x 16128 = 195,084,288 pixels, three bytes each in the output memmap.
PHONE = dict(width=3024, height=4032, scale=4, output_scale=4, fmt="png")


def test_a_phone_photo_at_4x_png_needs_the_memmap_and_the_encoded_file():
    need = image_need(**PHONE)
    assert need == ImageNeed(scratch=585_252_864, encoded=588_603_712)
    assert need.total == 1_173_856_576
    # Two photos on the volume at once; the final name is a link to the encoded file.
    assert need.in_flight(2) == 2_347_713_152


@pytest.mark.parametrize("free", [7_900_000_000, 3_100_000_000])
def test_small_windows_photo_fits_on_a_nearly_full_system_drive(tmp_path, monkeypatch, free):
    source = tmp_path / "photo.jpg"
    rng = np.random.default_rng(279)
    Image.fromarray(rng.integers(0, 256, (400, 400, 3), dtype=np.uint8)).save(source, quality=80)
    assert 90_000 <= source.stat().st_size <= 120_000
    with Image.open(source) as photo:
        width, height = photo.size
    monkeypatch.setattr(disk_space.sys, "platform", "win32")
    monkeypatch.setattr(disk_space, "volume_of", lambda _folder: volume(free, total=256 * GB))
    disk_space.require_image_room(
        {
            "output_path": str(tmp_path / "result.png"),
            "scratch_directory": str(tmp_path / "scratch"),
            "output_format": "png",
        },
        width,
        height,
        scale=4,
    )


def test_large_windows_video_cannot_consume_the_system_reserve(tmp_path, monkeypatch):
    free = 7_900_000_000
    monkeypatch.setattr(disk_space.sys, "platform", "win32")
    monkeypatch.setattr(disk_space, "volume_of", lambda _folder: volume(free, total=256 * GB))
    # Four minutes of 4K at 30 fps fits in the raw free space, but would leave under 3 GB.
    assert free - 3 * GB < disk_space.video_bytes(3840, 2160, 7200) < free
    with pytest.raises(DiskFullError, match="must stay free"):
        disk_space.require_video_room(
            {"output_video_path": str(tmp_path / "result.mp4")}, 3840, 2160, 7200
        )


def _batch_total(need, encoders):
    data = {"output_path": "/out/a.png", "scratch_directory": "/out/.localsr-job-x"}
    return sum(nbytes for _folder, nbytes in disk_space.image_claims(data, need, encoders))


def test_photo_batch_lanes_hold_two_more_memmaps_than_encoders():
    need = image_need(**PHONE)
    assert _batch_total(need, 2) == 4 * 585_252_864 + 2 * 588_603_712 == 3_518_218_880
    # The Neural Engine batch of SPAN runs six encoders.
    assert _batch_total(need, 6) == 8_213_645_184


def test_the_memmap_is_native_scale_and_the_encoded_file_is_the_saved_size():
    half = image_need(3024, 4032, scale=4, output_scale=2, fmt="png")
    assert half.scratch == 585_252_864
    assert half.encoded == encoded_bound("png", 6048, 8064)
    assert half.encoded < image_need(**PHONE).encoded


def test_a_target_size_is_the_encoded_size_and_the_memmap_stays_at_the_models_scale():
    sized = image_need(3024, 4032, 4, None, "png", target_pixels=(4500, 6000))
    assert sized.scratch == image_need(3024, 4032, 4, None, "png").scratch
    assert sized.encoded == image_need(4500, 6000, 1, None, "png").encoded
    # A target replaces the output scale, whatever it says.
    assert image_need(3024, 4032, 4, 2, "png", target_pixels=(4500, 6000)).encoded == sized.encoded


def test_every_format_has_its_own_bound_and_alpha_adds_to_the_ones_that_keep_it():
    width, height = 12096, 16128
    png = encoded_bound("png", width, height)
    assert png > 3 * width * height
    assert encoded_bound("tiff", width, height) == png == encoded_bound("tif", width, height)
    assert encoded_bound("png", width, height, alpha=True) > png
    lossy = {name: encoded_bound(name, width, height) for name in ("jpeg", "jpg", "webp", "heic")}
    assert lossy["jpg"] == lossy["jpeg"]
    assert lossy["heic"] < lossy["jpeg"] < png
    # JPEG has no alpha; the bound ignores it.
    assert encoded_bound("jpeg", width, height, alpha=True) == lossy["jpeg"]


@pytest.mark.parametrize(
    ("facts", "reserve"),
    [
        # The system volume keeps the platform's fixed floor, whatever its size.
        (volume(0, total=500 * GB, system=True), SYSTEM_FLOOR),
        (volume(0, total=60 * GB, system=True), SYSTEM_FLOOR),
        (volume(0, total=100 * GB, system=True), SYSTEM_FLOOR),
        # Any other volume keeps 1 GB.
        (volume(0, total=4000 * GB, system=False), 1 * GB),
    ],
)
def test_the_reserve_protects_the_system_volume_more_than_others(facts, reserve):
    assert reserve_for(facts) == reserve


def test_a_job_fits_when_its_need_stays_inside_free_space_minus_the_reserve(tmp_path):
    need = 1_173_856_576
    free = need + SYSTEM_FLOOR
    require_room([(tmp_path, need)], lookup=lambda _folder: volume(free))
    with pytest.raises(DiskFullError):
        require_room([(tmp_path, need)], lookup=lambda _folder: volume(free - 1))
    # Elsewhere than on the system volume only 1 GB stays free.
    require_room([(tmp_path, need)], lookup=lambda _folder: volume(need + GB, system=False))


def test_the_refusal_is_one_sentence_naming_the_folder_the_need_and_what_is_free(tmp_path):
    folder = tmp_path / "Pictures"
    free = 2_700_000_000 if sys.platform == "win32" else 4_700_000_000
    with pytest.raises(DiskFullError) as caught:
        require_room(
            [(folder / ".localsr-job-abc", 1_173_856_576)],
            lookup=lambda _folder: volume(free),
        )
    text = str(caught.value)
    assert text == (
        f'Not enough free disk space in "{folder}": about 1.2 GB is needed, '
        f"but only {free / GB:.1f} GB is free, and {SYSTEM_FLOOR / GB:.1f} GB "
        "must stay free so the computer keeps working."
    )
    assert "\n" not in text and "Errno" not in text


def test_files_on_one_volume_add_up_and_files_on_two_volumes_do_not(tmp_path):
    one = lambda _folder: volume(SYSTEM_FLOOR + 10 * GB + 30, total=100 * GB, device=1)  # noqa: E731
    require_room([(tmp_path, 10), (tmp_path / "a", 20)], lookup=one)
    # Room above the reserve for either claim, but not both on the same volume.
    with pytest.raises(DiskFullError):
        require_room([(tmp_path, 10 * GB), (tmp_path / "a", 10 * GB)], lookup=one)
    by_folder = lambda folder: (  # noqa: E731
        volume(30 * GB, total=100 * GB, device=1)
        if Path(folder) == tmp_path
        else volume(30 * GB, total=100 * GB, device=2)
    )
    require_room([(tmp_path, 10 * GB), (tmp_path / "other", 10 * GB)], lookup=by_folder)


def test_a_volume_is_the_system_volume_when_it_is_the_one_of_the_home_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _path: shutil._ntuple_diskusage(100 * GB, 40 * GB, 60 * GB)
    )
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    here = disk_space.volume_of(tmp_path / "does" / "not" / "exist" / "yet")
    assert (here.free, here.total, here.system) == (60 * GB, 100 * GB, True)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "somewhere-else"))
    monkeypatch.setattr(disk_space, "_system_devices", lambda: {-1})
    assert disk_space.volume_of(elsewhere).system is False


def test_a_full_disk_error_from_any_write_reads_as_the_clear_sentence(tmp_path):
    stage = PipelineStage("upscale", "span", "span.pth")
    write = OSError(errno.ENOSPC, "No space left on device", str(tmp_path / ".localsr-job-x" / "a"))
    try:
        raise PipelineStageError(stage, str(write)) from write
    except PipelineStageError as wrapped:
        found = disk_full_from(wrapped, tmp_path)
    assert isinstance(found, DiskFullError)
    assert str(found).startswith(f'No space was left on the disk to write in "{tmp_path}"')
    assert "Errno" not in str(found)
    quota = OSError(errno.EDQUOT, "Disc quota exceeded")
    assert disk_full_from(quota, None) is not None
    assert disk_full_from(OSError(errno.EACCES, "Permission denied"), tmp_path) is None
    assert disk_full_from(ValueError("no"), tmp_path) is None
    mapped = DiskFullError("already clear")
    assert disk_full_from(RuntimeError("x"), None) is None
    assert disk_full_from(mapped, tmp_path) is mapped


# --- through the image runner --------------------------------------------------


def _runner(tmp_path, emitted, process_image=None):
    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "model.pth", [])
    engine = SimpleNamespace(
        process_image=process_image or (lambda **_: pytest.fail("the engine must not start")),
        release_models_except=lambda *_: None,
        release_model=lambda *_: None,
    )
    adapter = SimpleNamespace(inspect=lambda path: info, release=lambda: None)
    return ImageJobRunner(
        engine=engine,
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _packet: None,
        preview_factory=lambda *a, **k: SimpleNamespace(close=lambda: None),
    )


def _job(tmp_path, scratch):
    source = tmp_path / "in.png"
    Image.new("RGB", (64, 48), (10, 20, 30)).save(source)
    return {
        "job_id": "job",
        "image_path": str(source),
        "model_path": "model.pth",
        "output_path": str(tmp_path / "out" / "result.png"),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "preview_enabled": False,
    }


def test_a_job_that_does_not_fit_fails_before_inference_and_leaves_nothing(tmp_path, monkeypatch):
    (tmp_path / "out").mkdir()
    scratch = tmp_path / "out" / ".localsr-job-0b8b2b39-6c1f-4d54-8f0e-5a5f2e2b8c11"
    scratch.mkdir()
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _path: shutil._ntuple_diskusage(100 * GB, 99 * GB, GB)
    )
    emitted = []
    with pytest.raises(DiskFullError) as caught:
        _runner(tmp_path, emitted).run("job", _job(tmp_path, scratch))
    assert f'in "{tmp_path / "out"}"' in str(caught.value)
    assert list(scratch.iterdir()) == []
    assert list((tmp_path / "out").iterdir()) == [scratch]
    assert not any(type(message).__name__ == "JobCompleted" for message in emitted)


def test_a_write_that_runs_out_of_space_is_named_and_removes_its_temporary_file(
    tmp_path, monkeypatch
):
    (tmp_path / "out").mkdir()
    scratch = tmp_path / "out" / ".localsr-job-0b8b2b39-6c1f-4d54-8f0e-5a5f2e2b8c11"
    scratch.mkdir()
    from localsr.core.output_writer import OutputWriter

    def process_image(**kwargs):
        writer = OutputWriter((3, 192, 256), temporary_directory=kwargs["temporary_directory"])
        writer.mmap[:] = 7
        return writer

    real_save = Image.Image.save

    def full_disk(self, fp, *args, **kwargs):
        if str(fp).endswith(".tmp"):
            Path(fp).write_bytes(b"partial")
            raise OSError(errno.ENOSPC, "No space left on device", str(fp))
        return real_save(self, fp, *args, **kwargs)

    monkeypatch.setattr(Image.Image, "save", full_disk)
    emitted = []
    with pytest.raises(OSError) as caught:
        _runner(tmp_path, emitted, process_image).run("job", _job(tmp_path, scratch))
    folder = tmp_path / "out"
    found = disk_full_from(caught.value, folder)
    assert found is not None and f'"{folder}"' in str(found)
    assert list(scratch.iterdir()) == []
    assert not (tmp_path / "out" / "result.png").exists()


def test_the_worker_reports_a_full_disk_in_words_and_flags_it(tmp_path, monkeypatch):
    import localsr.worker.server as server_module

    (tmp_path / "out").mkdir()
    scratch = tmp_path / "out" / ".localsr-job-0b8b2b39-6c1f-4d54-8f0e-5a5f2e2b8c11"
    scratch.mkdir()
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _path: shutil._ntuple_diskusage(100 * GB, 99 * GB, GB)
    )
    server = server_module.WorkerServer()
    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "model.pth", [])
    server.model_adapter = SimpleNamespace(inspect=lambda path: info, release=lambda: None)
    server.engine = SimpleNamespace(
        process_image=lambda **_: pytest.fail("the engine must not start"),
        release_model=lambda *_: None,
        release_models_except=lambda *_: None,
    )
    monkeypatch.setattr(server, "reader_thread_func", lambda: None)
    sent = []
    monkeypatch.setattr(server_module, "send_message", lambda message: sent.append(message))
    server.message_queue.put({"type": "job_request", "data": _job(tmp_path, scratch)})
    server.message_queue.put({"type": "shutdown_request"})
    server.run()
    failed = [json.loads(m.to_json())["data"] for m in sent if type(m).__name__ == "JobFailed"]
    assert len(failed) == 1
    assert failed[0]["disk_full"] is True
    assert failed[0]["error_message"].startswith("Not enough free disk space in ")
    assert list(scratch.iterdir()) == []


# --- photo batches, video and edit ----------------------------------------------


def _batch_jobs(tmp_path, count=3, size=(3024, 4032)):
    jobs = []
    for index in range(count):
        path = tmp_path / f"p{index}.jpg"
        Image.new("RGB", size).save(path, quality=1)
        jobs.append(
            {
                **_job(tmp_path, tmp_path / "scratch"),
                "job_id": f"j{index}",
                "image_path": str(path),
                "output_path": str(tmp_path / f"o{index}.png"),
            }
        )
    return jobs


def _batch_runner(tmp_path):
    from localsr.worker.image_batch import ImageBatchRunner

    emitted = []
    runner = ImageBatchRunner(
        engine=SimpleNamespace(),
        model_adapter=SimpleNamespace(),
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _packet: None,
    )
    return runner, emitted


def test_a_photo_batch_runs_with_fewer_encoders_when_the_usual_ones_do_not_fit(
    tmp_path, monkeypatch
):
    from localsr.worker.image_batch import DEFAULT_ENCODERS

    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "m.pth", [])
    jobs = _batch_jobs(tmp_path)
    runner, emitted = _batch_runner(tmp_path)
    need = image_need(3024, 4032, 4, None, "png", False)
    # Room, above the reserve, for the memmaps and files of two encoders but not of three.
    free = _batch_total(need, 2) + SYSTEM_FLOOR
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _path: shutil._ntuple_diskusage(500 * GB, 0, free)
    )
    assert runner._encoders_that_fit(jobs, info) == 2 < DEFAULT_ENCODERS
    assert any("2 encoders" in getattr(message, "message", "") for message in emitted)


def test_a_photo_batch_gives_its_photos_back_when_not_even_one_encoder_fits(tmp_path, monkeypatch):
    # The arithmetic below is about encoders: the reserve is pinned at 1 GB.
    monkeypatch.setenv("LOCALSR_DISK_RESERVE_BYTES", str(1 * GB))
    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "m.pth", [])
    jobs = _batch_jobs(tmp_path)
    runner, emitted = _batch_runner(tmp_path)
    monkeypatch.setattr(
        disk_space, "disk_usage", lambda _path: shutil._ntuple_diskusage(500 * GB, 0, 26 * GB)
    )
    monkeypatch.setattr(
        disk_space,
        "volume_of",
        lambda folder: Volume(device=1, free=3 * GB, total=500 * GB, system=False),
    )
    assert runner._encoders_that_fit(jobs, info) is None
    assert any("one at a time" in getattr(message, "message", "") for message in emitted)


def test_a_batch_of_unreadable_photos_is_left_to_fail_on_its_own(tmp_path):
    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "m.pth", [])
    jobs = _batch_jobs(tmp_path, count=2)
    for job in jobs:
        Path(job["image_path"]).write_bytes(b"not a picture")
    runner, _ = _batch_runner(tmp_path)
    from localsr.worker.image_batch import DEFAULT_ENCODERS

    assert runner._encoders_that_fit(jobs, info) == DEFAULT_ENCODERS


def test_photo_batch_disk_check_inspects_every_jobs_volumes(tmp_path, monkeypatch):
    """A tight volume on jobs[1] (output or scratch) must throttle or refuse the batch."""
    # The arithmetic below is about encoders: the reserve is pinned at 1 GB.
    monkeypatch.setenv("LOCALSR_DISK_RESERVE_BYTES", str(1 * GB))
    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "m.pth", [])
    vol_big = tmp_path / "big"
    vol_tight = tmp_path / "tight"
    vol_big.mkdir()
    vol_tight.mkdir()
    jobs = _batch_jobs(tmp_path, count=2, size=(1000, 1000))
    jobs[0]["scratch_directory"] = str(vol_big / "scratch0")
    jobs[0]["output_temporary_directory"] = str(vol_big)
    jobs[0]["output_path"] = str(vol_big / "out0.png")
    jobs[1]["scratch_directory"] = str(vol_big / "scratch1")
    jobs[1]["output_temporary_directory"] = str(vol_tight)
    jobs[1]["output_path"] = str(vol_tight / "out1.png")

    need = image_need(1000, 1000, 4, None, "png", False)
    # Tight volume fits 1 encoded file above reserve, not 2.
    tight_free = need.encoded + 1 * GB + 1024

    def fake_volume(folder):
        if Path(folder).is_relative_to(vol_tight):
            return Volume(device=2, free=tight_free, total=50 * GB, system=False)
        return Volume(device=1, free=500 * GB, total=500 * GB, system=False)

    monkeypatch.setattr(disk_space, "volume_of", fake_volume)
    runner, _ = _batch_runner(tmp_path)
    assert runner._encoders_that_fit(jobs, info) == 1

    # Now make jobs[1]'s scratch volume too small for even 1 encoder while jobs[0] stays big.
    jobs[1]["output_temporary_directory"] = str(vol_big)
    jobs[1]["output_path"] = str(vol_big / "out1.png")
    jobs[1]["scratch_directory"] = str(vol_tight / "scratch1")
    monkeypatch.setattr(
        disk_space,
        "volume_of",
        lambda folder: (
            Volume(device=2, free=1 * GB + 1024, total=50 * GB, system=False)
            if Path(folder).is_relative_to(vol_tight)
            else Volume(device=1, free=500 * GB, total=500 * GB, system=False)
        ),
    )
    assert runner._encoders_that_fit(jobs, info) is None


def test_photo_batch_disk_check_measures_raw_and_heic_batches(tmp_path, monkeypatch):
    """RAW and macOS HEIC batches are measured instead of skipping require_room."""
    # The arithmetic below is about encoders: the reserve is pinned at 1 GB.
    monkeypatch.setenv("LOCALSR_DISK_RESERVE_BYTES", str(1 * GB))
    import os
    import subprocess
    import sys

    from tests.test_dng_output import make_bayer_dng

    info = NormalizedModelInfo("Test", 4, 3, 3, True, False, 1, 1, "m.pth", [])
    runner, _ = _batch_runner(tmp_path)

    def tiny_volume(_folder):
        return Volume(device=1, free=1 * GB + 1024, total=50 * GB, system=False)

    monkeypatch.setattr(disk_space, "volume_of", tiny_volume)

    raw_path = make_bayer_dng(tmp_path / "shot.dng", width=256, height=256)
    raw_jobs = [
        {
            **_job(tmp_path, tmp_path / "scratch"),
            "job_id": f"raw-{i}",
            "image_path": str(raw_path),
            "output_path": str(tmp_path / f"raw-{i}.png"),
        }
        for i in range(2)
    ]
    assert runner._encoders_that_fit(raw_jobs, info) is None

    if sys.platform == "darwin" and os.access("/usr/bin/sips", os.X_OK):
        seed = tmp_path / "seed.png"
        Image.new("RGB", (256, 256), (20, 40, 60)).save(seed)
        heic_path = tmp_path / "shot.heic"
        subprocess.run(
            ["/usr/bin/sips", "-s", "format", "heic", str(seed), "--out", str(heic_path)],
            check=True,
            capture_output=True,
        )
        heic_jobs = [
            {
                **_job(tmp_path, tmp_path / "scratch"),
                "job_id": f"heic-{i}",
                "image_path": str(heic_path),
                "output_path": str(tmp_path / f"heic-{i}.png"),
            }
            for i in range(2)
        ]
        assert runner._encoders_that_fit(heic_jobs, info) is None


def test_a_failure_of_one_photo_of_a_batch_is_the_clear_sentence_and_flagged(tmp_path):
    runner, emitted = _batch_runner(tmp_path)
    fields = disk_space.failure_fields(
        OSError(errno.ENOSPC, "No space left on device", str(tmp_path / "x")), tmp_path / "o.png"
    )
    assert fields["disk_full"] is True and "Errno" not in fields["error_message"]
    assert disk_space.failure_fields(ValueError("bad"), None) == {"error_message": "bad"}


def test_a_video_needs_two_encoded_files_and_a_master_when_another_program_encodes_it():
    encoded = 3840 * 2160 * 1800 // 20 + (1 << 20)
    assert disk_space.video_bytes(3840, 2160, 1800) == 2 * encoded == 1_495_089_152
    assert disk_space.video_bytes(3840, 2160, 1800, master=True) == 2 * encoded + 13_436_928_000


def test_the_desktop_host_mirror_agrees_with_the_shared_cases(monkeypatch):
    """The Rust mirror (desktop/src-tauri/src/disk_room.rs) is tested against the same file."""
    path = Path(__file__).parent / "fixtures" / "disk_estimate_cases.json"
    cases = json.loads(path.read_text(encoding="utf-8"))
    for case in cases["images"]:
        need = image_need(
            case["width"],
            case["height"],
            case["scale"],
            case["output_scale"],
            case["format"],
            case["alpha"],
            case.get("bit_depth", 8),
        )
        assert (need.scratch, need.encoded) == (case["scratch"], case["encoded"])
    for case in cases["reserves"]:
        facts = volume(0, case["total"], case["system"])
        with monkeypatch.context() as platform:
            platform.setattr(disk_space.sys, "platform", "darwin")
            assert reserve_for(facts) == case["reserve"]
            platform.setattr(disk_space.sys, "platform", "win32")
            assert reserve_for(facts) == case["windows_reserve"]
    for case in cases["scaled_reserves"]:
        facts = volume(0, case["total"], case["system"])
        with monkeypatch.context() as platform:
            platform.setattr(disk_space.sys, "platform", "darwin")
            assert reserve_for(facts, case["need"]) == case["reserve"]
            platform.setattr(disk_space.sys, "platform", "win32")
            assert reserve_for(facts, case["need"]) == case["windows_reserve"]
    for case in cases["videos"]:
        got = disk_space.video_bytes(case["width"], case["height"], case["frames"], case["master"])
        assert got == case["bytes"]
    for case in cases["sizes"]:
        assert disk_space.format_size(case["bytes"]) == case["text"]


def test_saving_a_result_never_copies_it_whole_into_one_array(tmp_path, monkeypatch):
    """A transposed array handed to Pillow is first copied to a contiguous one, whole: a
    second full-size copy of a result that can be 600 MB, beside the picture itself."""
    from localsr.core.image_io import ImageManager
    from localsr.core.output_writer import OutputWriter

    handed = []
    real = Image.fromarray
    monkeypatch.setattr(
        Image,
        "fromarray",
        lambda array, *a, **k: handed.append(array.nbytes) or real(array, *a, **k),
    )
    with OutputWriter((3, 1200, 900), temporary_directory=tmp_path) as writer:
        writer.mmap[0] = 200
        writer.mmap[1] = 100
        writer.mmap[2] = 50
        ImageManager().save(
            writer,
            str(tmp_path / "out.png"),
            format="png",
            scale=4,
            output_scale=4,
            temporary_directory=tmp_path,
        )
        whole = writer.mmap.nbytes
    assert handed and max(handed) <= whole // 4
    with Image.open(tmp_path / "out.png") as saved:
        assert saved.size == (900, 1200)
        assert saved.getpixel((0, 0)) == (200, 100, 50)
        assert saved.getpixel((899, 1199)) == (200, 100, 50)


def test_a_route_the_engine_gave_up_is_a_note_on_the_finished_result(tmp_path):
    emitted = []
    runner = _runner(tmp_path, emitted, process_image=lambda **_: pytest.fail("not reached"))
    note = "Running on the standard path: the faster one was not ready in time."
    runner.engine.take_notes = lambda: [note]
    notes = runner._take_engine_notes()
    assert notes == [note]
    # An engine without notes (a fake, an older backend) adds none.
    del runner.engine.take_notes
    assert runner._take_engine_notes() == []


def test_low_step_room_judges_headroom_above_the_volume_reserve(tmp_path, monkeypatch):
    assert (
        disk_space.low_step_room(
            tmp_path, lookup=lambda _p: Volume(1, SYSTEM_FLOOR + GB - 1, 500 * GB, system=True)
        )
        is True
    )
    assert (
        disk_space.low_step_room(
            tmp_path, lookup=lambda _p: Volume(1, SYSTEM_FLOOR + GB, 500 * GB, system=True)
        )
        is False
    )
    assert (
        disk_space.low_step_room(
            tmp_path, lookup=lambda _p: Volume(2, 1_999_999_999, 500 * GB, system=False)
        )
        is True
    )
    assert (
        disk_space.low_step_room(
            tmp_path, lookup=lambda _p: Volume(2, 2_000_000_000, 500 * GB, system=False)
        )
        is False
    )

    monkeypatch.setenv("LOCALSR_DISK_RESERVE_BYTES", "0")
    assert (
        disk_space.low_step_room(
            tmp_path, lookup=lambda _p: Volume(1, 999_999_999, 500 * GB, system=True)
        )
        is True
    )
    assert (
        disk_space.low_step_room(
            tmp_path, lookup=lambda _p: Volume(1, 1_000_000_000, 500 * GB, system=True)
        )
        is False
    )

    def fail_lookup(_p):
        raise OSError("unreadable")

    assert disk_space.low_step_room(tmp_path, lookup=fail_lookup) is False


def test_output_folder_permission_and_missing_errors_name_the_folder_plainly(tmp_path):
    out_dir = tmp_path / "Pictures" / "Exports"
    scratch = out_dir / ".localsr-job-0b8b2b39-6c1f-4d54-8f0e-5a5f2e2b8c11"
    staged = scratch / ".localsr-image-12345678.tmp"
    output = out_dir / "photo_upscaled_4x.png"

    denied = OSError(errno.EACCES, "Permission denied", str(staged))
    denied_fields = disk_space.failure_fields(denied, output)
    assert f'"{out_dir}"' in denied_fields["error_message"]
    assert "Errno" not in denied_fields["error_message"]
    assert ".localsr-" not in denied_fields["error_message"]
    assert "disk_full" not in denied_fields

    rofs_code = getattr(errno, "EROFS", errno.EACCES)
    rofs = OSError(rofs_code, "Read-only file system", str(staged))
    rofs_fields = disk_space.failure_fields(rofs, output)
    assert f'"{out_dir}"' in rofs_fields["error_message"]
    assert "Errno" not in rofs_fields["error_message"]
    assert ".localsr-" not in rofs_fields["error_message"]

    missing_dir = OSError(errno.ENOENT, "No such file or directory", str(staged))
    missing_fields = disk_space.failure_fields(missing_dir, output)
    assert f'"{out_dir}"' in missing_fields["error_message"]
    assert "Errno" not in missing_fields["error_message"]
    assert ".localsr-" not in missing_fields["error_message"]

    gone_source = tmp_path / "Sources" / "gone.png"
    missing_src = OSError(errno.ENOENT, "No such file or directory", str(gone_source))
    src_fields = disk_space.failure_fields(missing_src, output)
    assert str(out_dir) not in src_fields["error_message"]
    assert "gone.png" in src_fields["error_message"]
    assert "Errno" not in src_fields["error_message"]


def test_subprocess_disk_full_messages_are_flagged_as_disk_full(tmp_path):
    from localsr.core.external_ffmpeg import ExternalFFmpegError
    from localsr.core.system_codecs import SystemCodecsError
    from localsr.core.video_io import VideoStageError

    out_dir = tmp_path / "VideoOut"
    out_dir.mkdir()
    output = out_dir / "clip.mp4"

    ff_err = ExternalFFmpegError(
        "External FFmpeg failed during encode: av_interleaved_write_frame(): No space left on device"
    )
    wrapped_ff = VideoStageError("external encode", str(ff_err))
    wrapped_ff.__cause__ = ff_err
    ff_fields = disk_space.failure_fields(wrapped_ff, output, video_request={"container": "mp4"})
    assert ff_fields["disk_full"] is True
    assert f'"{out_dir}"' in ff_fields["error_message"]

    sys_err = SystemCodecsError(
        "System codecs failed during HEVC export: Error Domain=NSCocoaErrorDomain Code=640 "
        '"You can\'t save the file because the volume is out of space."'
    )
    wrapped_sys = VideoStageError("encode", str(sys_err))
    wrapped_sys.__cause__ = sys_err
    sys_fields = disk_space.failure_fields(wrapped_sys, output, video_request={"container": "mp4"})
    assert sys_fields["disk_full"] is True
    assert f'"{out_dir}"' in sys_fields["error_message"]


@pytest.mark.skipif(
    sys.platform != "darwin" or not os.access("/usr/bin/sips", os.X_OK),
    reason="macOS sips required",
)
def test_heic_save_to_full_volume_reports_disk_full_and_leaves_no_partial_file(
    tmp_path, monkeypatch
):
    import subprocess

    from localsr.core.image_io import _encode_with_macos

    monkeypatch.setattr(disk_space, "disk_usage", shutil.disk_usage)

    dmg = tmp_path / "tiny.dmg"
    mnt = tmp_path / "mnt"
    mnt.mkdir()
    subprocess.run(
        [
            "hdiutil",
            "create",
            "-size",
            "30m",
            "-fs",
            "APFS",
            "-volname",
            "LSR_HEIC",
            "-ov",
            str(dmg),
        ],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["hdiutil", "attach", "-nobrowse", "-mountpoint", str(mnt), str(dmg)],
        check=True,
        capture_output=True,
    )
    try:
        out_dir = mnt / "heic_out"
        out_dir.mkdir()
        ballast = mnt / "ballast.bin"
        free = shutil.disk_usage(mnt).free
        with open(ballast, "wb") as handle:
            rem = max(0, free - 4096)
            chunk = b"\0" * (256 * 1024)
            while rem > 0:
                step = min(len(chunk), rem)
                try:
                    handle.write(chunk[:step])
                except OSError:
                    break
                rem -= step

        rng = np.random.default_rng(11)
        img = Image.fromarray(rng.integers(0, 256, size=(256, 256, 3), dtype=np.uint8))
        staged = out_dir / ".localsr-image-test.tmp"
        with pytest.raises(OSError) as caught:
            _encode_with_macos(img, staged, 100)
        fields = disk_space.failure_fields(caught.value, out_dir / "result.heic")
        assert fields.get("disk_full") is True, fields
        assert f'"{out_dir}"' in fields["error_message"]
        assert "sips --help" not in fields["error_message"]
    finally:
        subprocess.run(["hdiutil", "detach", "-force", str(mnt)], capture_output=True)


def test_available_bytes_uses_important_usage_when_larger_on_macos(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_space.sys, "platform", "darwin")
    monkeypatch.setattr(
        disk_space,
        "disk_usage",
        lambda _path: shutil._ntuple_diskusage(200 * GB, 150 * GB, 50 * GB),
    )
    monkeypatch.setattr(disk_space, "_important_usage_bytes", lambda _path: 90 * GB)
    assert disk_space.available_bytes(tmp_path) == 90 * GB
    assert disk_space.volume_of(tmp_path).free == 90 * GB

    monkeypatch.setattr(disk_space, "_important_usage_bytes", lambda _path: 30 * GB)
    assert disk_space.available_bytes(tmp_path) == 50 * GB
    assert disk_space.volume_of(tmp_path).free == 50 * GB

    for fallback in (0, -1, None):
        monkeypatch.setattr(disk_space, "_important_usage_bytes", lambda _path, v=fallback: v)
        assert disk_space.available_bytes(tmp_path) == 50 * GB

    def broken(_path):
        raise OSError("CoreFoundation lookup failed")

    monkeypatch.setattr(disk_space, "_important_usage_bytes", broken)
    assert disk_space.available_bytes(tmp_path) == 50 * GB


def test_available_bytes_uses_disk_usage_on_non_macos(tmp_path, monkeypatch):
    monkeypatch.setattr(disk_space.sys, "platform", "linux")
    monkeypatch.setattr(
        disk_space,
        "disk_usage",
        lambda _path: shutil._ntuple_diskusage(200 * GB, 150 * GB, 50 * GB),
    )
    monkeypatch.setattr(
        disk_space,
        "_important_usage_bytes",
        lambda _path: pytest.fail("macOS CoreFoundation lookup must not run off darwin"),
    )
    assert disk_space.available_bytes(tmp_path) == 50 * GB
    assert disk_space.volume_of(tmp_path).free == 50 * GB


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS CoreFoundation required")
def test_available_bytes_on_macos_uses_real_corefoundation_for_home(monkeypatch):
    monkeypatch.setattr(disk_space, "disk_usage", shutil.disk_usage)
    home = Path.home()
    statvfs_free = shutil.disk_usage(home).free
    cf_free = disk_space._important_usage_bytes(home)
    available = disk_space.available_bytes(home)
    assert isinstance(cf_free, int) and cf_free > 0
    assert isinstance(available, int) and available > 0
    assert cf_free >= statvfs_free - GB
    assert available >= statvfs_free - GB


def test_fits_save_memory_rejects_reported_large_case_and_admits_normal_case(tmp_path, monkeypatch):
    import psutil

    gib = 1024**3
    large_w, large_h = 24_000, 16_000
    large_px = large_w * large_h

    # At least the three identifiable 32-bit float RGB copies (13.824 GB) must be budgeted.
    large_need = disk_space.save_memory_bytes(large_px, large_px, "fits", bit_depth=16)
    assert large_need >= 36 * large_px
    # Source-plane work is still counted when downscaling from a large native output.
    resized_need = disk_space.save_memory_bytes(large_px, 6_000 * 4_000, "fits", bit_depth=16)
    assert resized_need > disk_space.save_memory_bytes(
        6_000 * 4_000, 6_000 * 4_000, "fits", bit_depth=16
    )

    with pytest.raises(ValueError, match="needs about .* GB of memory.*8 GB"):
        disk_space.require_save_memory(
            "fits", large_px, large_w, large_h, bit_depth=16, total_memory=8 * gib
        )

    # Normal-sized FITS outputs fit on an 8 GiB computer.
    disk_space.require_save_memory(
        "fits", 4096 * 4096, 4096, 4096, bit_depth=16, total_memory=8 * gib
    )
    disk_space.require_save_memory(
        "fits", 8000 * 6000, 8000, 6000, bit_depth=16, total_memory=8 * gib
    )

    # End-to-end admission through require_image_room refuses 6000x4000 @ 4x without allocating.
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=8 * gib))
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    base = {
        "output_path": str(out_dir / "result.fits"),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "output_format": "fits",
        "output_bit_depth": 16,
    }
    with pytest.raises(ValueError, match="needs about .* GB of memory.*8 GB"):
        disk_space.require_image_room(base, 6000, 4000, scale=4)
    disk_space.require_image_room(base, 2048, 2048, scale=2)


def test_streamed_prores_hq_reserves_two_high_bitrate_outputs(tmp_path, monkeypatch):
    claims = []
    monkeypatch.setattr(disk_space, "require_room", claims.extend)
    pixels = 1920 * 1080 * 300
    disk_space.require_video_room(
        {"output_video_path": str(tmp_path / "result.mov"), "video_codec": "prores_hq"},
        1920,
        1080,
        300,
    )
    # At around 220 Mbit/s for 1080p30, reserve half a byte per pixel for each copy.
    assert claims == [(tmp_path, pixels + 2 * (1 << 20))]


@pytest.mark.parametrize("bit_depth,per_copy", [(8, 0.9), (10, 1.125)])
def test_ffv1_reserves_two_lossless_copies(tmp_path, monkeypatch, bit_depth, per_copy):
    # GUI test R2 B2-06: a 3x FFV1 export of 240 frames at 960x540 was let through with
    # "about 15 MB" and ran out of room at the final mux: the file reached 19 MB before the
    # mux needed a second copy. FFV1 is lossless, so the lossy 1/20 byte per pixel is no
    # bound; reserve what a lossless master takes, twice.
    claims = []
    monkeypatch.setattr(disk_space, "require_room", claims.extend)
    disk_space.require_video_room(
        {
            "output_video_path": str(tmp_path / "result.mkv"),
            "video_codec": "ffv1",
            "video_bit_depth": bit_depth,
        },
        960,
        540,
        240,
    )
    pixels = 960 * 540 * 240
    assert claims == [(tmp_path, 2 * int(pixels * per_copy) + 2 * (1 << 20))]
    assert claims[0][1] > 2 * 19_000_000


def test_a_small_data_volume_takes_a_small_job(monkeypatch):
    """A2-12: a USB stick or SD card only needs room for the files, not the 1 GB a
    data volume keeps without a known job; the system volume keeps its full reserve."""
    monkeypatch.delenv("LOCALSR_DISK_RESERVE_BYTES", raising=False)
    stick = volume(34_000_000, 32 * 1024 * 1024, False)
    require_room([("/stick", 2_000_000)], lookup=lambda _folder: stick)
    with pytest.raises(DiskFullError, match="38 MB must stay free"):
        require_room([("/stick", 152_000_000)], lookup=lambda _folder: stick)
    system = volume(34_000_000, 500_000_000_000, True)
    with pytest.raises(DiskFullError):
        require_room([("/home", 2_000_000)], lookup=lambda _folder: system)


def test_require_image_room_enforces_max_edge_and_one_gigapixel_output_cap(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import psutil

    gib = 1024**3
    monkeypatch.setattr(psutil, "virtual_memory", lambda: SimpleNamespace(total=512 * gib))
    monkeypatch.setattr(disk_space, "require_room", lambda _claims: None)

    base = {
        "output_path": str(tmp_path / "huge.png"),
        "output_format": "png",
        "output_bit_depth": 8,
    }
    # Edge > 65,535 (66,000 x 16,000 = 1.056 GP and width > MAX_EDGE).
    with pytest.raises(ValueError, match="larger than LocalSR writes"):
        disk_space.require_image_room(base, 16_500, 1_000, scale=4)

    # Both edges <= 65,535, but total pixels > 1,000,000,000 (36,000 x 32,000 = 1.152 GP).
    with pytest.raises(ValueError, match="larger than LocalSR writes"):
        disk_space.require_image_room(base, 9_000, 8_000, scale=4)

    # Fallback 8-bit TIFF BigTIFF check still takes priority when LOCALSR_TIFF_FAST=0.
    monkeypatch.setenv("LOCALSR_TIFF_FAST", "0")
    tiff_data = {
        "output_path": str(tmp_path / "huge.tif"),
        "output_format": "tif",
        "output_bit_depth": 8,
        "target_pixels": [32_000, 35_000],
    }
    with pytest.raises(ValueError, match="BigTIFF"):
        disk_space.require_image_room(tiff_data, 8_000, 8_750, scale=4, alpha=True)
