import json
import threading
import tracemalloc

import pytest

from localsr.automation import (
    FileFingerprint,
    Reporter,
    WatchLedger,
    _unique_output_path,
    _watch,
    build_automation_parser,
    discover_watch_files,
    run_automation_cli,
    stable_watch_candidates,
)


def test_watch_discovers_supported_files_but_never_its_output_or_partials(tmp_path):
    incoming = tmp_path / "incoming"
    output = incoming / "LocalSR output"
    incoming.mkdir()
    output.mkdir()
    good = incoming / "photo.PNG"
    good.write_bytes(b"image")
    (incoming / "upload.png.part").write_bytes(b"partial")
    (incoming / ".hidden.jpg").write_bytes(b"hidden")
    (incoming / "notes.txt").write_text("no", encoding="utf-8")
    (output / "photo_localsr_4x.png").write_bytes(b"own output")

    assert discover_watch_files(incoming, output) == [good.resolve()]


def test_watch_waits_for_unchanged_fingerprint_and_persists_deduplication(tmp_path):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    output.mkdir()
    source = incoming / "photo.png"
    source.write_bytes(b"first")
    ledger_path = output / ".state.json"
    ledger = WatchLedger(ledger_path)
    observations = {}

    assert not stable_watch_candidates(
        [source], ledger=ledger, observations=observations, stable_seconds=2, now=10
    )
    source.write_bytes(b"changed")
    assert not stable_watch_candidates(
        [source], ledger=ledger, observations=observations, stable_seconds=2, now=12
    )
    ready = stable_watch_candidates(
        [source], ledger=ledger, observations=observations, stable_seconds=2, now=14
    )
    assert [path for path, _ in ready] == [source]
    ledger.mark_completed(*ready[0])

    restarted = WatchLedger(ledger_path)
    assert restarted.is_completed(source, FileFingerprint.from_path(source))
    assert not stable_watch_candidates(
        [source], ledger=restarted, observations={}, stable_seconds=0, now=20
    )


def test_large_watch_queue_remains_bounded_without_running_inference(tmp_path):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    output.mkdir()
    for index in range(2_000):
        (incoming / f"fixture-{index:04}.png").touch()

    tracemalloc.start()
    files = discover_watch_files(incoming, output)
    ledger = WatchLedger(output / ".state.json")
    observations = {}
    stable_watch_candidates(
        files, ledger=ledger, observations=observations, stable_seconds=0, now=1
    )
    ready = stable_watch_candidates(
        files, ledger=ledger, observations=observations, stable_seconds=0, now=2
    )
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    assert len(files) == len(ready) == len(observations) == 2_000
    assert peak < 32 * 1024 * 1024


def test_output_allocation_never_overwrites_source_or_previous_result(tmp_path):
    source = tmp_path / "photo.png"
    source.write_bytes(b"source")
    first = tmp_path / "photo_localsr_4x.png"
    first.write_bytes(b"previous")
    output = _unique_output_path(
        source,
        tmp_path,
        output_format="png",
        scale=4,
        video_container="mp4",
    )
    assert output.name == "photo_localsr_4x_1.png"


@pytest.mark.parametrize("stem", ["a" * 251, "ü" * 125 + "a"])
def test_unique_output_path_fits_long_and_multibyte_filenames(tmp_path, stem):
    source = tmp_path / f"{stem}.png"
    first = _unique_output_path(
        source, tmp_path, output_format="png", scale=4, video_container="mp4"
    )
    assert first.suffix == ".png"
    assert first.stem.endswith("_localsr_4x")
    assert len(first.name.encode("utf-8")) <= 255
    first.write_bytes(b"one")

    second = _unique_output_path(
        source, tmp_path, output_format="png", scale=4, video_container="mp4"
    )
    assert second.suffix == ".png"
    assert second.stem.endswith("_localsr_4x_1")
    assert len(second.name.encode("utf-8")) <= 255
    second.write_bytes(b"two")


def test_automation_parser_exposes_process_benchmark_and_watch_commands():
    parser = build_automation_parser()
    process = parser.parse_args(["process", "a.png", "--output", "out"])
    benchmark = parser.parse_args(["benchmark", "--json"])
    watch = parser.parse_args(["watch", "incoming", "--output", "out", "--once"])
    assert process.command == "process"
    assert benchmark.command == "benchmark" and benchmark.json
    assert watch.command == "watch" and watch.once
    assert process.video_codec == "av1" and process.external_ffmpeg == ""


@pytest.mark.parametrize(
    "arguments,message",
    [
        (["--video-codec", "ffv1"], "MKV"),
        (["--video-codec", "h264"], "No FFmpeg was found"),
        (["--video-codec", "av1", "--video-container", "mov"], "HEVC or Apple ProRes"),
        (["--video-codec", "prores", "--video-container", "mov"], "codecs of macOS"),
        (["--video-codec", "hevc", "--video-container", "mov"], "codecs of macOS"),
    ],
)
def test_automation_rejects_codec_choices_that_cannot_run(arguments, message, monkeypatch):
    from localsr.automation import AutomationError, _validate_automation_args

    monkeypatch.setattr("localsr.core.media_bridge.system_codecs_available", lambda: False)
    monkeypatch.setattr("localsr.core.media_bridge.implicit_user_ffmpeg", lambda: None)
    args = build_automation_parser().parse_args(["process", "a.mp4", "--output", "out", *arguments])
    with pytest.raises(AutomationError, match=message):
        _validate_automation_args(args)


def test_automation_allows_h264_when_the_system_codecs_can_write_it(monkeypatch):
    from localsr.automation import _validate_automation_args

    monkeypatch.setattr("localsr.core.media_bridge.system_codecs_available", lambda: True)
    args = build_automation_parser().parse_args(
        ["process", "a.mp4", "--output", "out", "--video-codec", "h264"]
    )
    _validate_automation_args(args)


def test_json_reporter_emits_machine_readable_json(capsys):
    Reporter(json_lines=True).emit("progress", completed=2, total=3)
    assert json.loads(capsys.readouterr().out) == {
        "completed": 2,
        "event": "progress",
        "total": 3,
    }


def test_watch_once_waits_for_stability_then_processes_and_records(tmp_path):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    source = incoming / "photo.png"
    source.write_bytes(b"stable fixture")
    args = build_automation_parser().parse_args(
        [
            "watch",
            str(incoming),
            "--output",
            str(output),
            "--stable-seconds",
            "1",
            "--poll-seconds",
            "1",
            "--once",
        ]
    )

    class FakeRunner:
        def __init__(self):
            self.reporter = Reporter(json_lines=True)
            self.cancel_event = threading.Event()
            self.processed = []

        def process(self, path, destination, **_options):
            self.processed.append((path, destination))

    runner = FakeRunner()
    now = [0.0]
    result = _watch(
        args,
        runner,
        "cpu",
        clock=lambda: now[0],
        sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )

    assert result == 0
    assert runner.processed == [(source.resolve(), output.resolve())]
    ledger = WatchLedger(output / ".localsr-watch-state.json")
    assert ledger.is_completed(source, FileFingerprint.from_path(source))


def test_watch_reports_processing_cancellation_without_mislabeling_it_as_failure(tmp_path, capsys):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    source = incoming / "photo.png"
    source.write_bytes(b"stable fixture")
    args = build_automation_parser().parse_args(
        [
            "watch",
            str(incoming),
            "--output",
            str(output),
            "--stable-seconds",
            "0",
            "--poll-seconds",
            "1",
            "--once",
        ]
    )

    class CancellingRunner:
        def __init__(self):
            self.reporter = Reporter(json_lines=True)
            self.cancel_event = threading.Event()

        def process(self, *_args, **_options):
            raise InterruptedError("fixture cancellation")

    runner = CancellingRunner()
    now = [0.0]
    result = _watch(
        args,
        runner,
        "cpu",
        clock=lambda: now[0],
        sleeper=lambda seconds: now.__setitem__(0, now[0] + seconds),
    )
    events = [json.loads(line)["event"] for line in capsys.readouterr().out.splitlines()]

    assert result == 130
    assert "cancelled" in events
    assert "job_failed" not in events


def test_process_command_isolates_input_failures_and_continues(monkeypatch, tmp_path):
    calls = []

    class FakeRunner:
        def __init__(self, reporter, cancel_event):
            self.reporter = reporter
            self.cancel_event = cancel_event

        def process(self, source, _output, **_options):
            calls.append(source)
            if source.name == "broken.png":
                raise RuntimeError("fixture failure")

        def close(self):
            pass

    monkeypatch.setattr("localsr.automation.AutomationRunner", FakeRunner)
    monkeypatch.setattr("localsr.automation.select_device", lambda _device: "cpu")
    result = run_automation_cli(
        [
            "process",
            str(tmp_path / "broken.png"),
            str(tmp_path / "good.png"),
            "--output",
            str(tmp_path / "out"),
            "--json",
        ]
    )

    assert result == 1
    assert [path.name for path in calls] == ["broken.png", "good.png"]


def test_process_command_reports_cooperative_cancellation_as_130(monkeypatch, tmp_path):
    events = []

    class FakeRunner:
        def __init__(self, reporter, cancel_event):
            self.reporter = reporter
            self.cancel_event = cancel_event

        def process(self, *_args, **_options):
            raise InterruptedError("fixture cancellation")

        def close(self):
            events.append("closed")

    monkeypatch.setattr("localsr.automation.AutomationRunner", FakeRunner)
    monkeypatch.setattr("localsr.automation.select_device", lambda _device: "cpu")
    result = run_automation_cli(
        ["process", str(tmp_path / "photo.png"), "--output", str(tmp_path / "out")]
    )

    assert result == 130
    assert events == ["closed"]


def test_watch_rejects_non_finite_polling_without_starting(monkeypatch, tmp_path):
    closed = []

    class FakeRunner:
        def __init__(self, reporter, cancel_event):
            pass

        def close(self):
            closed.append(True)

    monkeypatch.setattr("localsr.automation.AutomationRunner", FakeRunner)
    result = run_automation_cli(
        [
            "watch",
            str(tmp_path),
            "--output",
            str(tmp_path / "out"),
            "--poll-seconds",
            "nan",
        ]
    )
    assert result == 2
    assert closed == [True]


def test_watch_tries_a_failing_file_again_only_after_it_changes(tmp_path):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    source = incoming / "photo.png"
    source.write_bytes(b"broken fixture")
    args = build_automation_parser().parse_args(
        [
            "watch",
            str(incoming),
            "--output",
            str(output),
            "--stable-seconds",
            "1",
            "--poll-seconds",
            "1",
        ]
    )

    class FailingRunner:
        def __init__(self):
            self.reporter = Reporter(json_lines=True)
            self.cancel_event = threading.Event()
            self.attempts = 0

        def process(self, path, destination, **_options):
            self.attempts += 1
            raise RuntimeError("cannot decode")

    runner = FailingRunner()
    now = [0.0]
    polls = [0]

    def sleeper(seconds):
        now[0] += seconds
        polls[0] += 1
        if polls[0] == 10:
            source.write_bytes(b"replaced fixture, longer")  # the user replaces the file
        if polls[0] >= 20:
            runner.cancel_event.set()

    _watch(args, runner, "cpu", clock=lambda: now[0], sleeper=sleeper)
    assert runner.attempts == 2  # once as found, once after the change


def test_automation_writes_mov_and_heic_only_where_macos_provides_them(monkeypatch):
    from localsr.automation import AutomationError, _validate_automation_args

    arguments = ["process", "a.mp4", "--output", "out", "--format", "heic"]
    mov = ["--video-codec", "prores", "--video-container", "mov"]
    monkeypatch.setattr("localsr.core.media_bridge.system_codecs_available", lambda: True)
    monkeypatch.setattr("localsr.automation.sys.platform", "darwin")
    _validate_automation_args(build_automation_parser().parse_args([*arguments, *mov]))
    monkeypatch.setattr("localsr.automation.sys.platform", "linux")
    with pytest.raises(AutomationError, match="HEIC output needs macOS"):
        _validate_automation_args(build_automation_parser().parse_args(arguments))


class _IdleRunner:
    def __init__(self):
        self.reporter = Reporter(json_lines=True)
        self.cancel_event = threading.Event()
        self.processed = []

    def process(self, path, destination, **_options):
        self.processed.append(path)


@pytest.mark.parametrize("relation", ["same", "output_holds_input"])
def test_watch_refuses_an_output_folder_that_would_hide_every_input(tmp_path, relation):
    from localsr.automation import AutomationError

    outer = tmp_path / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    (inner / "photo.png").write_bytes(b"fixture")
    watched, output = (inner, inner) if relation == "same" else (inner, outer)
    args = build_automation_parser().parse_args(
        ["watch", str(watched), "--output", str(output), "--once"]
    )
    runner = _IdleRunner()
    with pytest.raises(AutomationError, match="output folder"):
        _watch(args, runner, "cpu")
    assert runner.processed == []


def test_watch_stops_at_once_on_a_signal_instead_of_finishing_the_poll_sleep(tmp_path):
    import time

    incoming = tmp_path / "incoming"
    incoming.mkdir()
    args = build_automation_parser().parse_args(
        ["watch", str(incoming), "--output", str(tmp_path / "out"), "--poll-seconds", "30"]
    )
    runner = _IdleRunner()
    threading.Timer(0.3, runner.cancel_event.set).start()
    started = time.monotonic()
    assert _watch(args, runner, "cpu") == 130
    assert time.monotonic() - started < 5


def test_automation_accepts_h264_when_only_an_installed_ffmpeg_can_write_it(monkeypatch):
    from localsr.automation import AutomationError, _validate_automation_args

    monkeypatch.setattr("localsr.core.media_bridge.system_codecs_available", lambda: False)
    args = build_automation_parser().parse_args(
        ["process", "a.mp4", "--output", "out", "--video-codec", "h264"]
    )
    monkeypatch.setattr("localsr.core.media_bridge.implicit_user_ffmpeg", lambda: object())
    _validate_automation_args(args)
    monkeypatch.setattr("localsr.core.media_bridge.implicit_user_ffmpeg", lambda: None)
    with pytest.raises(AutomationError, match="No FFmpeg was found"):
        _validate_automation_args(args)


def test_cli_colour_model_keeps_its_colour_for_a_grey_source(tmp_path, monkeypatch):
    from types import SimpleNamespace

    import numpy as np
    from PIL import Image

    from localsr import automation
    from localsr.core.output_writer import OutputWriter

    source = tmp_path / "grey.png"
    Image.new("L", (16, 12), 128).convert("RGB").save(source)
    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _model_id: (SimpleNamespace(name="DDColor"), tmp_path / "ddcolor.pth"),
    )
    runner = automation.AutomationRunner(Reporter())

    def colourise(**kwargs):
        writer = OutputWriter((3, 12, 16), dtype=np.uint8, temporary_directory=str(tmp_path))
        writer.mmap[:] = np.array([200, 120, 60], dtype=np.uint8)[:, None, None]
        writer.mmap.flush()
        return writer

    monkeypatch.setattr(
        runner.adapter, "inspect", lambda _path: SimpleNamespace(scale=1, architecture="DDColor")
    )
    monkeypatch.setattr(runner.engine, "process_image", colourise)
    result = runner.process(
        source,
        tmp_path / "out",
        model_id="ddcolor_modelscope",
        device="cpu",
        output_scale=1,
        output_format="png",
        video_container="mp4",
        tile_size=0,
        halo=0,
        precision="fp32",
        preserve_metadata=False,
        jpeg_quality=95,
        crf=20,
    )

    pixels = np.asarray(Image.open(result["output_path"]).convert("RGB"))
    assert tuple(pixels[0, 0]) == (200, 120, 60)


def test_cli_colour_model_runs_a_video_as_the_colour_stage(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from localsr import automation
    from localsr.core import video_pipeline

    source = tmp_path / "grey.mp4"
    source.write_bytes(b"not decoded: the job is captured")
    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _model_id: (
            SimpleNamespace(name="DDColor", recommended_halo=16, time_factor=2.0),
            tmp_path / "ddcolor.pth",
        ),
    )
    runner = automation.AutomationRunner(Reporter())
    monkeypatch.setattr(
        runner.adapter, "inspect", lambda _path: SimpleNamespace(scale=1, architecture="DDColor")
    )
    seen = {}

    def capture(config, *_args, **_kwargs):
        seen["config"] = config
        return SimpleNamespace(elapsed_seconds=0.0)

    monkeypatch.setattr(video_pipeline, "run_video_job", capture)
    runner.process(
        source,
        tmp_path / "out",
        model_id="ddcolor_modelscope",
        device="cpu",
        output_scale=1,
        output_format="png",
        video_container="mp4",
        tile_size=0,
        halo=0,
        precision="fp32",
        preserve_metadata=False,
        jpeg_quality=95,
        crf=20,
    )

    config = seen["config"]
    assert config.model_path == ""
    assert config.model_info is None
    (stage,) = config.preprocess_stages
    assert stage.step_id == "colour"
    assert stage.fix == "colour"
    assert stage.model_path == str(tmp_path / "ddcolor.pth")
    assert stage.halo == 16


def test_cli_halo_floors_at_model_recommended_halo_for_images_and_videos(tmp_path, monkeypatch):
    """C3 follow-up: CLI --halo respects the model's recommended_halo floor (e.g. DAT2 32 px)
    just like the desktop app, while preserving explicit values above that minimum."""
    from types import SimpleNamespace

    import numpy as np
    from PIL import Image

    from localsr import automation
    from localsr.core import video_pipeline
    from localsr.core.model_catalog import CATALOG_BY_ID
    from localsr.core.output_writer import OutputWriter

    dat2 = CATALOG_BY_ID["bhi_dat2_real_x4"]
    assert dat2.recommended_halo == 32

    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _model_id: (dat2, tmp_path / "dat2.safetensors"),
    )
    runner = automation.AutomationRunner(Reporter())
    monkeypatch.setattr(
        runner.adapter, "inspect", lambda _path: SimpleNamespace(scale=4, architecture="DAT")
    )

    image = tmp_path / "arch.png"
    Image.new("RGB", (16, 16), (120, 130, 140)).save(image)
    image_halos: list[int] = []

    def fake_process_image(**kwargs):
        image_halos.append(kwargs["halo"])
        writer = OutputWriter((3, 64, 64), dtype=np.uint8, temporary_directory=str(tmp_path))
        writer.mmap[:] = 128
        writer.mmap.flush()
        return writer

    monkeypatch.setattr(runner.engine, "process_image", fake_process_image)

    # Default CLI halo (16) and smaller explicit values are raised to DAT2's 32 px floor;
    # an explicit halo above the floor (48) is kept.
    for requested in (8, 16, 48):
        runner.process(
            image,
            tmp_path / f"out-img-{requested}",
            model_id="bhi_dat2_real_x4",
            device="cpu",
            output_scale=4,
            output_format="png",
            video_container="mp4",
            tile_size=256,
            halo=requested,
            precision="fp32",
            preserve_metadata=False,
            jpeg_quality=95,
            crf=20,
        )
    assert image_halos == [32, 32, 48]

    # Video jobs apply the same recommended_halo floor.
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"not decoded: the job is captured")
    video_halos: list[int] = []

    def capture_video(config, *_args, **_kwargs):
        video_halos.append(config.halo)
        return SimpleNamespace(elapsed_seconds=0.0)

    monkeypatch.setattr(video_pipeline, "run_video_job", capture_video)
    for requested in (16, 48):
        runner.process(
            clip,
            tmp_path / f"out-vid-{requested}",
            model_id="bhi_dat2_real_x4",
            device="cpu",
            output_scale=4,
            output_format="png",
            video_container="mp4",
            tile_size=256,
            halo=requested,
            precision="fp32",
            preserve_metadata=False,
            jpeg_quality=95,
            crf=20,
        )
    assert video_halos == [32, 48]


def test_cli_refuses_terms_gated_model_without_explicit_accept_flag(tmp_path, monkeypatch):
    import hashlib
    from dataclasses import replace
    from types import SimpleNamespace

    import numpy as np
    from PIL import Image

    from localsr import automation
    from localsr.core.model_catalog import CATALOG_BY_ID
    from localsr.core.output_writer import OutputWriter

    weights = b"fake-nc-weights"
    model_dir = tmp_path / "models"
    model_dir.mkdir()
    (model_dir / "gated_nc.safetensors").write_bytes(weights)
    monkeypatch.setenv("LOCALSR_MODEL_DIR", str(model_dir))

    gated = replace(
        CATALOG_BY_ID["localsr_quick_x4_v1"],
        model_id="gated_nc_x4",
        name="Gated Non-Commercial x4",
        filename="gated_nc.safetensors",
        size_bytes=len(weights),
        sha256=hashlib.sha256(weights).hexdigest(),
        license_name="CC BY-NC-SA 4.0",
        commercial_use_status="not-allowed",
    )
    monkeypatch.setitem(automation.CATALOG_BY_ID, "gated_nc_x4", gated)

    def fake_init(self, reporter, cancel_event=None):
        self.reporter = reporter
        self.cancel_event = cancel_event or automation.threading.Event()
        self.adapter = SimpleNamespace(
            inspect=lambda _p: SimpleNamespace(scale=4, architecture="SPAN"),
            release=lambda: None,
        )

        def fake_process(**_kw):
            w = OutputWriter((3, 32, 32), dtype=np.uint8, temporary_directory=str(tmp_path))
            w.mmap[:] = 128
            w.mmap.flush()
            return w

        self.engine = SimpleNamespace(process_image=fake_process, release_all=lambda: None)

    monkeypatch.setattr(automation.AutomationRunner, "__init__", fake_init)

    source = tmp_path / "in.png"
    Image.new("RGB", (8, 8), (10, 20, 30)).save(source)
    out_dir = tmp_path / "out"

    # Without --accept-model-terms: both process and watch must refuse with exit code 2!
    rc = automation.run_automation_cli(
        ["process", str(source), "--output", str(out_dir), "--model", "gated_nc_x4"]
    )
    assert rc == 2

    watch_dir = tmp_path / "watch"
    watch_dir.mkdir()
    rc_watch = automation.run_automation_cli(
        ["watch", str(watch_dir), "--output", str(out_dir), "--model", "gated_nc_x4", "--once"]
    )
    assert rc_watch == 2

    # With --accept-model-terms: runs and writes the output cleanly.
    rc_ok = automation.run_automation_cli(
        [
            "process",
            str(source),
            "--output",
            str(out_dir),
            "--model",
            "gated_nc_x4",
            "--accept-model-terms",
        ]
    )
    assert rc_ok == 0


def test_plain_reporter_prints_completed_outputs_and_benchmark_summary_without_tile_spam(capsys):
    reporter = Reporter(json_lines=False)
    reporter.emit(
        "job_started",
        input_path="/in/a.png",
        output_path="/out/a_localsr_4x.png",
        model_id="localsr_quick_x4_v1",
        device="cpu",
    )
    reporter.emit("progress", input_path="/in/a.png", completed=1, total=4, percentage=25.0)
    reporter.emit(
        "job_completed",
        input_path="/in/a.png",
        output_path="/out/a_localsr_4x.png",
        model_id="localsr_quick_x4_v1",
        device="cpu",
        scale=4,
        elapsed_seconds=0.2,
    )
    reporter.emit("benchmark_progress", completed=1, total=5, percentage=20.0)
    reporter.emit(
        "benchmark_completed",
        result={
            "workload_version": "localsr-benchmark-v1",
            "model_name": "SPAN 4x NomosUni — Quick",
            "device": "cpu",
            "score": 412.5,
            "end_to_end_fps": 25.18,
            "median_inference_ms": 39.7,
        },
    )
    err_lines = capsys.readouterr().err.splitlines()
    assert err_lines == [
        "/out/a_localsr_4x.png",
        "SPAN 4x NomosUni — Quick on cpu: score 412.5 (25.18 fps, median 39.7 ms)",
    ]


@pytest.mark.parametrize(
    "bad_args",
    [
        ["--halo", "100000"],
        ["--tile-size", "1000000"],
        ["--scale", "999"],
        ["--scale", "5"],
    ],
)
def test_automation_rejects_excessive_scale_tile_size_and_halo(bad_args):
    from localsr.automation import AutomationError, _validate_automation_args

    args = build_automation_parser().parse_args(
        ["process", "a.png", "--output", "out", "--model", "localsr_quick_x4_v1", *bad_args]
    )
    with pytest.raises(AutomationError):
        _validate_automation_args(args)


def test_cli_model_choices_exclude_internal_step_models_and_default_scale_follows_model():
    from localsr.automation import _processing_kwargs, _validate_automation_args

    parser = build_automation_parser()
    for step_only in (
        "localsr_diagnosis_v2",
        "migan",
        "birefnet_general",
        "cidnet_lowlight",
        "localsr_faces_x1",
    ):
        with pytest.raises(SystemExit):
            parser.parse_args(["process", "a.png", "--output", "out", "--model", step_only])

    args_1x = parser.parse_args(
        ["process", "a.png", "--output", "out", "--model", "scunet_color_real_psnr"]
    )
    _validate_automation_args(args_1x)
    assert _processing_kwargs(args_1x, "cpu")["output_scale"] == 1

    args_2x = parser.parse_args(
        ["process", "a.png", "--output", "out", "--model", "realesrgan_x2plus"]
    )
    _validate_automation_args(args_2x)
    assert _processing_kwargs(args_2x, "cpu")["output_scale"] == 2


def test_process_rejects_oversized_webp_and_jpeg_before_running_inference(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from PIL import Image

    from localsr import automation

    webp_in = tmp_path / "wide_webp.png"
    Image.new("RGB", (4096, 16), (40, 80, 120)).save(webp_in)
    jpeg_in = tmp_path / "wide_jpeg.png"
    Image.new("RGB", (16384, 16), (40, 80, 120)).save(jpeg_in)

    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _mid: (SimpleNamespace(name="Quick"), tmp_path / "quick.safetensors"),
    )
    runner = automation.AutomationRunner(Reporter(json_lines=True))
    monkeypatch.setattr(
        runner.adapter, "inspect", lambda _p: SimpleNamespace(scale=4, architecture="SPAN")
    )
    ran_inference = []
    monkeypatch.setattr(
        runner.engine,
        "process_image",
        lambda **_kw: ran_inference.append(True),
    )

    with pytest.raises(ValueError, match="WebP.*16383"):
        runner.process(
            webp_in,
            tmp_path / "out",
            model_id="localsr_quick_x4_v1",
            device="cpu",
            output_scale=4,
            output_format="webp",
            video_container="mp4",
            tile_size=256,
            halo=16,
            precision="fp32",
            preserve_metadata=False,
            jpeg_quality=95,
            crf=18,
        )
    with pytest.raises(ValueError, match="JPEG.*65500"):
        runner.process(
            jpeg_in,
            tmp_path / "out",
            model_id="localsr_quick_x4_v1",
            device="cpu",
            output_scale=4,
            output_format="jpg",
            video_container="mp4",
            tile_size=256,
            halo=16,
            precision="fp32",
            preserve_metadata=False,
            jpeg_quality=95,
            crf=18,
        )
    assert ran_inference == []


def test_cli_video_cancellation_discards_partial_output_instead_of_completing(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    from localsr import automation
    from localsr.core import video_pipeline

    source = tmp_path / "clip.mp4"
    source.write_bytes(b"stub")
    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _mid: (SimpleNamespace(name="Quick"), tmp_path / "quick.safetensors"),
    )
    cancel_event = threading.Event()
    runner = automation.AutomationRunner(Reporter(json_lines=True), cancel_event)
    monkeypatch.setattr(
        runner.adapter, "inspect", lambda _p: SimpleNamespace(scale=4, architecture="SPAN")
    )
    captured = {}

    def fake_video_job(config, _engine, cancel, **_kw):
        captured["keep_partial"] = config.keep_partial
        cancel.set()
        if not config.keep_partial:
            raise InterruptedError("cancelled")
        return SimpleNamespace(
            output_path=str(tmp_path / "out" / "clip_partial.mp4"),
            partial=True,
            elapsed_seconds=0.1,
            output_duration_seconds=0.1,
        )

    monkeypatch.setattr(video_pipeline, "run_video_job", fake_video_job)
    with pytest.raises(InterruptedError):
        runner.process(
            source,
            tmp_path / "out",
            model_id="localsr_quick_x4_v1",
            device="cpu",
            output_scale=4,
            output_format="png",
            video_container="mp4",
            tile_size=256,
            halo=16,
            precision="fp32",
            preserve_metadata=False,
            jpeg_quality=95,
            crf=18,
        )
    assert captured["keep_partial"] is False


def test_setup_errors_exit_with_code_2_before_per_file_processing(tmp_path, monkeypatch):
    import os
    import sys

    from localsr import automation

    good1 = tmp_path / "a.png"
    good2 = tmp_path / "b.png"
    good1.write_bytes(b"a")
    good2.write_bytes(b"b")

    # 1. --output pointing to a regular file exits 2 immediately without running files.
    not_a_dir = tmp_path / "file_out"
    not_a_dir.write_text("not a dir", encoding="utf-8")
    calls = []

    class SpyRunner:
        def __init__(self, reporter, cancel_event):
            self.reporter = reporter
            self.cancel_event = cancel_event

        def process(self, source, *_args, **_kw):
            calls.append(source)

        def close(self):
            pass

    monkeypatch.setattr(automation, "AutomationRunner", SpyRunner)
    assert (
        run_automation_cli(
            ["process", str(good1), str(good2), "--output", str(not_a_dir), "--device", "cpu"]
        )
        == 2
    )
    assert calls == []

    # 2. Read-only --output directory exits 2 immediately without running inference.
    if sys.platform != "win32" and os.geteuid() != 0:
        ro_dir = tmp_path / "ro_out"
        ro_dir.mkdir()
        ro_dir.chmod(0o555)
        try:
            assert (
                run_automation_cli(
                    ["process", str(good1), "--output", str(ro_dir), "--device", "cpu"]
                )
                == 2
            )
            assert calls == []
        finally:
            ro_dir.chmod(0o755)

    # 3. Unavailable --device exits 2.
    monkeypatch.setattr(
        "localsr.core.hardware.get_capability_report",
        lambda: {"devices": [{"id": "cpu", "type": "cpu"}]},
    )
    assert (
        run_automation_cli(
            ["process", str(good1), "--output", str(tmp_path / "ok"), "--device", "cuda:99"]
        )
        == 2
    )


def test_watch_ignores_tilde_locks_and_hidden_subfolders(tmp_path):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    output.mkdir()
    good = incoming / "sub" / "photo.png"
    good.parent.mkdir()
    good.write_bytes(b"ok")
    (incoming / "~$office_lock.png").write_bytes(b"lock")
    (incoming / "backup.png~").write_bytes(b"bak")
    hidden_sub = incoming / ".Trash"
    hidden_sub.mkdir()
    (hidden_sub / "trashed.png").write_bytes(b"trash")

    assert discover_watch_files(incoming, output) == [good.resolve()]


def test_watch_skips_candidate_deleted_or_modified_while_earlier_file_processes(tmp_path, capsys):
    incoming = tmp_path / "incoming"
    output = tmp_path / "output"
    incoming.mkdir()
    first = incoming / "01_first.png"
    vanished = incoming / "02_vanished.png"
    rewritten = incoming / "03_rewritten.png"
    for p in (first, vanished, rewritten):
        p.write_bytes(b"initial")

    args = build_automation_parser().parse_args(
        [
            "watch",
            str(incoming),
            "--output",
            str(output),
            "--stable-seconds",
            "1",
            "--poll-seconds",
            "1",
            "--once",
        ]
    )

    class MutatingRunner:
        def __init__(self):
            self.reporter = Reporter(json_lines=True)
            self.cancel_event = threading.Event()
            self.calls = []

        def process(self, path, _dest, **_kw):
            self.calls.append((path.name, path.read_bytes()))
            if path.name == "01_first.png":
                vanished.unlink()
                rewritten.write_bytes(b"updated mid-batch")

    runner = MutatingRunner()
    now = [0.0]
    rc = _watch(
        args,
        runner,
        "cpu",
        clock=lambda: now[0],
        sleeper=lambda s: now.__setitem__(0, now[0] + s),
    )
    events = [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    assert rc == 0
    assert [e for e in events if e["event"] == "job_failed"] == []
    assert runner.calls == [
        ("01_first.png", b"initial"),
        ("03_rewritten.png", b"updated mid-batch"),
    ]


def test_select_device_auto_prefers_discrete_gpu_over_integrated_gpu(monkeypatch):
    from localsr.automation import select_device

    devices = [
        {
            "id": "directml:0",
            "type": "directml",
            "name": "Intel(R) UHD Graphics 620 (DirectML)",
            "total_memory": 16 * 1024**3,
            "is_integrated": True,
        },
        {
            "id": "directml:1",
            "type": "directml",
            "name": "NVIDIA GeForce RTX 4060 Laptop GPU (DirectML)",
            "total_memory": 8 * 1024**3,
            "is_integrated": False,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * 1024**3,
            "is_integrated": False,
        },
    ]
    monkeypatch.setattr("localsr.core.hardware._read_verdicts", lambda: {})
    monkeypatch.setattr("localsr.core.hardware.get_capability_report", lambda: {"devices": devices})
    assert select_device("auto") == "directml:1"


def test_select_device_auto_skips_igpu_measured_slower_than_cpu(monkeypatch):
    from localsr.automation import select_device

    devices = [
        {
            "id": "directml:0",
            "type": "directml",
            "name": "Intel(R) UHD Graphics 620 (DirectML)",
            "total_memory": 16 * 1024**3,
            "is_integrated": True,
        },
        {
            "id": "cpu",
            "type": "cpu",
            "name": "CPU",
            "total_memory": 16 * 1024**3,
            "is_integrated": False,
        },
    ]
    verdicts = {
        "span_photo_x4": {
            "accepted": True,
            "device_id": "directml:0",
            "device": "Intel UHD Graphics 620 (DirectML)",
            "gpu_ms": 950.0,
            "cpu_ms": 420.0,
        }
    }
    monkeypatch.setattr("localsr.core.hardware._read_verdicts", lambda: verdicts)
    monkeypatch.setattr("localsr.core.hardware.get_capability_report", lambda: {"devices": devices})
    assert select_device("auto") == "cpu"


def _overlap_runner(tmp_path, monkeypatch, seen):
    """An AutomationRunner whose engine returns a 4x result as one finished tile, as
    InferenceEngine.process_image hands it on (writer.strip_precompressor set)."""
    from types import SimpleNamespace

    import numpy as np
    from PIL import Image

    from localsr import automation
    from localsr.core.output_writer import OutputWriter

    source = tmp_path / "photo.png"
    rng = np.random.default_rng(451)
    Image.fromarray(rng.integers(0, 256, (313, 400, 3), dtype=np.uint8)).save(source)
    monkeypatch.setattr(
        automation,
        "_trusted_model",
        lambda _model_id: (SimpleNamespace(name="x4"), tmp_path / "x4.safetensors"),
    )
    runner = automation.AutomationRunner(Reporter())
    monkeypatch.setattr(
        runner.adapter,
        "inspect",
        lambda _path: SimpleNamespace(scale=4, architecture="ESRGAN", out_channels=3),
    )
    result_pixels = rng.integers(0, 256, (3, 313 * 4, 400 * 4), dtype=np.uint8)

    def upscale(**kwargs):
        pre = kwargs.get("strip_precompressor")
        seen.append(pre)
        _, height, width = result_pixels.shape
        writer = OutputWriter(
            result_pixels.shape, dtype=np.uint8, temporary_directory=str(tmp_path)
        )
        writer.mmap[:] = result_pixels
        if pre is not None:
            tile = SimpleNamespace(out_x=0, out_y=0, out_w=width, out_h=height)
            pre.on_tile_completed(writer.mmap, tile, width, height)
            writer.strip_precompressor = pre
        return writer

    monkeypatch.setattr(runner.engine, "process_image", upscale)
    return runner, source, result_pixels


@pytest.mark.parametrize("output_format", ["png", "tif"])
def test_cli_compresses_the_strips_while_the_tiles_run_as_the_app_does(
    tmp_path, monkeypatch, output_format
):
    import numpy as np
    from PIL import Image

    from localsr.core import png_writer

    monkeypatch.delenv("LOCALSR_OVERLAP_EXPORT", raising=False)
    monkeypatch.delenv("LOCALSR_FAST_EXPORT", raising=False)
    strips_at_save = []
    real_strip = png_writer._strip
    monkeypatch.setattr(
        png_writer, "_strip", lambda *a, **k: strips_at_save.append(1) or real_strip(*a, **k)
    )
    seen = []
    runner, source, pixels = _overlap_runner(tmp_path, monkeypatch, seen)
    result = runner.process(
        source,
        tmp_path / "out",
        model_id="x4",
        device="cpu",
        output_scale=4,
        output_format=output_format,
        video_container="mp4",
        tile_size=256,
        halo=16,
        precision="fp32",
        preserve_metadata=False,
        jpeg_quality=95,
        crf=20,
    )
    assert len(seen) == 1 and seen[0] is not None
    assert seen[0].fmt == ("png" if output_format == "png" else "tiff")
    assert seen[0].size == (1600, 1252) and seen[0].grayscale is False
    if output_format == "png":
        # Every strip was deflated by the pre-compressor (on the "tile" above), none at save.
        assert len(strips_at_save) == seen[0].submitted_strips == -(-1252 // png_writer.STRIP_ROWS)
    saved = np.asarray(Image.open(result["output_path"]).convert("RGB")).transpose(2, 0, 1)
    assert np.array_equal(saved, pixels)


def test_cli_does_not_precompress_a_result_saved_below_the_models_scale(tmp_path, monkeypatch):
    seen = []
    runner, source, _pixels = _overlap_runner(tmp_path, monkeypatch, seen)
    runner.process(
        source,
        tmp_path / "out",
        model_id="x4",
        device="cpu",
        output_scale=2,
        output_format="png",
        video_container="mp4",
        tile_size=256,
        halo=16,
        precision="fp32",
        preserve_metadata=False,
        jpeg_quality=95,
        crf=20,
    )
    assert seen == [None]
