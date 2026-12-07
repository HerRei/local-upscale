"""Non-interactive LocalSR processing, benchmark, and watch-folder commands."""

from __future__ import annotations

import argparse
import json
import math
import os
import signal
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from localsr.core.image_formats import (
    SUPPORTED_INPUT_EXTENSIONS,
    is_video_input,
    require_dng_source,
)
from localsr.core.model_catalog import CATALOG_BY_ID, ModelStore
from localsr.core.output_writer import default_work_directory

WORKLOAD_MODEL_ID = "span_photo_x4"

WATCH_STATE_SCHEMA = "localsr-watch-state-v1"
IGNORED_PARTIAL_SUFFIXES = frozenset(
    {".tmp", ".part", ".partial", ".crdownload", ".download", ".swp"}
)


class AutomationError(RuntimeError):
    pass


class Reporter:
    def __init__(self, json_lines: bool = False) -> None:
        self.json_lines = json_lines

    def emit(self, event: str, **data: object) -> None:
        payload = {"event": event, **data}
        if self.json_lines:
            print(json.dumps(payload, sort_keys=True), flush=True)
        else:
            message = data.get("message") or data.get("output_path") or event.replace("_", " ")
            print(str(message), file=sys.stderr, flush=True)


def _atomic_json_write(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, indent=2, sort_keys=True), encoding="utf-8")
        os.replace(temporary, path)
    finally:
        try:
            temporary.unlink()
        except FileNotFoundError:
            pass


@dataclass(frozen=True)
class FileFingerprint:
    size: int
    modified_ns: int

    @classmethod
    def from_path(cls, path: Path) -> FileFingerprint:
        status = path.stat()
        return cls(size=int(status.st_size), modified_ns=int(status.st_mtime_ns))

    def key(self) -> str:
        return f"{self.size}:{self.modified_ns}"


class WatchLedger:
    """Small, atomically persisted completion ledger for restart-safe watches."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.completed: dict[str, str] = {}
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
            if document.get("schema") == WATCH_STATE_SCHEMA and isinstance(
                document.get("completed"), dict
            ):
                self.completed = {
                    str(key): str(value) for key, value in document["completed"].items()
                }
        except (FileNotFoundError, OSError, ValueError, TypeError):
            self.completed = {}

    def is_completed(self, path: Path, fingerprint: FileFingerprint) -> bool:
        return self.completed.get(str(path.resolve())) == fingerprint.key()

    def mark_completed(self, path: Path, fingerprint: FileFingerprint) -> None:
        self.completed[str(path.resolve())] = fingerprint.key()
        _atomic_json_write(
            self.path,
            {"schema": WATCH_STATE_SCHEMA, "completed": self.completed},
        )


@dataclass
class StableObservation:
    fingerprint: FileFingerprint
    unchanged_since: float


def discover_watch_files(input_directory: Path, output_directory: Path) -> list[Path]:
    """Return supported, non-partial files without descending into LocalSR output."""
    input_root = input_directory.resolve(strict=True)
    output_root = output_directory.resolve(strict=True)
    discovered: list[Path] = []
    seen: set[Path] = set()
    for candidate in input_root.rglob("*"):
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_file() or resolved in seen:
            continue
        if resolved == output_root or output_root in resolved.parents:
            continue
        if resolved.name.startswith(".") or resolved.suffix.lower() in IGNORED_PARTIAL_SUFFIXES:
            continue
        if resolved.suffix.lower() not in SUPPORTED_INPUT_EXTENSIONS:
            continue
        seen.add(resolved)
        discovered.append(resolved)
    return sorted(discovered, key=lambda path: str(path).casefold())


def stable_watch_candidates(
    files: list[Path],
    *,
    ledger: WatchLedger,
    observations: dict[Path, StableObservation],
    stable_seconds: float,
    now: float,
) -> list[tuple[Path, FileFingerprint]]:
    current = set(files)
    for stale in set(observations) - current:
        observations.pop(stale, None)

    ready: list[tuple[Path, FileFingerprint]] = []
    for path in files:
        try:
            fingerprint = FileFingerprint.from_path(path)
        except OSError:
            observations.pop(path, None)
            continue
        if ledger.is_completed(path, fingerprint):
            observations.pop(path, None)
            continue
        previous = observations.get(path)
        if previous is None or previous.fingerprint != fingerprint:
            observations[path] = StableObservation(fingerprint, now)
            continue
        if now - previous.unchanged_since >= stable_seconds:
            ready.append((path, fingerprint))
    return ready


def select_device(requested: str) -> str:
    if requested != "auto":
        return requested
    from localsr.core.hardware import get_capability_report

    devices = get_capability_report()["devices"]
    return str(next((device["id"] for device in devices if device["id"] != "cpu"), "cpu"))


def _trusted_model(model_id: str) -> tuple[object, str]:
    model = CATALOG_BY_ID.get(model_id)
    if model is None:
        raise AutomationError(f"Unknown catalog model: {model_id}")
    store = ModelStore()
    if not store.is_installed(model):
        raise AutomationError(
            f"{model.name} is not installed with its expected SHA-256 digest. "
            "Download it from the LocalSR model library first."
        )
    return model, str(store.path_for(model))


def _unique_output_path(
    source: Path,
    output_directory: Path,
    *,
    output_format: str,
    scale: int,
    video_container: str,
    image_sequence: bool = False,
) -> Path:
    from localsr.core.output_publish import fit_output_stem

    extension = "frames" if video_container == "sequence" else video_container
    suffix = f".{extension}" if image_sequence or is_video_input(source) else f".{output_format}"
    tag = f"_localsr_{scale}x"
    ending = f"{tag}{suffix}"
    stem = fit_output_stem(output_directory, source.stem, ending)
    candidate = output_directory / f"{stem}{ending}"
    index = 1
    while candidate.exists() or candidate.resolve(strict=False) == source.resolve(strict=False):
        ending = f"{tag}_{index}{suffix}"
        stem = fit_output_stem(output_directory, source.stem, ending)
        candidate = output_directory / f"{stem}{ending}"
        index += 1
    return candidate


class AutomationRunner:
    def __init__(self, reporter: Reporter, cancel_event: threading.Event | None = None) -> None:
        from localsr.core.inference import InferenceEngine
        from localsr.core.model_adapter import ModelAdapter

        self.reporter = reporter
        self.cancel_event = cancel_event or threading.Event()
        self.adapter = ModelAdapter()
        self.engine = InferenceEngine(self.adapter)

    def close(self) -> None:
        self.engine.release_all()
        self.adapter.release()

    def process(
        self,
        source: Path,
        output_directory: Path,
        *,
        model_id: str,
        device: str,
        output_scale: int,
        output_format: str,
        video_container: str,
        tile_size: int,
        halo: int,
        precision: str,
        preserve_metadata: bool,
        jpeg_quality: int,
        crf: int,
        video_codec: str = "av1",
        external_ffmpeg: str = "",
        video_bit_depth: int = 8,
        image_sequence: bool = False,
        sequence_fps: float | None = None,
        accepted_terms: bool = False,
    ) -> dict[str, object]:
        source = source.resolve(strict=True)
        if not image_sequence and (
            not source.is_file() or source.suffix.lower() not in SUPPORTED_INPUT_EXTENSIONS
        ):
            raise AutomationError(f"Unsupported input: {source}")
        output_directory.mkdir(parents=True, exist_ok=True)
        output_directory = output_directory.resolve(strict=True)
        model, model_path = _trusted_model(model_id)
        if getattr(model, "terms_acceptance_required", False) and not accepted_terms:
            raise AutomationError(
                f"{model.name} requires license acceptance ({getattr(model, 'license_name', 'custom terms')}). "
                "Review its terms and pass --accept-model-terms to use it."
            )
        model_info = self.adapter.inspect(model_path)
        native_scale = int(model_info.scale)
        if not 1 <= output_scale <= native_scale:
            raise AutomationError(
                f"{model.name} supports output scales from 1× through {native_scale}×."
            )
        output = _unique_output_path(
            source,
            output_directory,
            output_format=output_format,
            scale=output_scale,
            video_container=video_container,
            image_sequence=image_sequence,
        )
        self.reporter.emit(
            "job_started",
            input_path=str(source),
            output_path=str(output),
            model_id=model_id,
            device=device,
        )

        started = time.monotonic()
        if image_sequence or is_video_input(source):
            from localsr.core.external_ffmpeg import ExternalFFmpegError
            from localsr.core.media_bridge import load_media_bridge
            from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig, run_video_job

            try:
                user_ffmpeg = load_media_bridge(external_ffmpeg)
            except ExternalFFmpegError as error:
                raise AutomationError(str(error)) from error

            primary_path, primary_info, stages = model_path, model_info, ()
            if model_info.architecture == "DDColor":
                # The colour model returns chroma only, so it runs as the colour stage (key
                # frames and propagation) with no main model, as the app sends it.
                primary_path, primary_info = "", None
                stages = (
                    VideoFixStage(
                        model_path=str(model_path),
                        model_info=model_info,
                        model_id=model_id,
                        halo=model.recommended_halo,
                        fix="colour",
                        time_factor=model.time_factor,
                        step_id="colour",
                    ),
                )
            result = run_video_job(
                VideoJobConfig(
                    video_path=str(source),
                    model_path=primary_path,
                    output_video_path=str(output),
                    model_info=primary_info,
                    preprocess_stages=stages,
                    device_str=device,
                    precision_str=precision,
                    tile_size=tile_size,
                    halo=halo,
                    safe_memory=True,
                    container=video_container,
                    video_codec=video_codec,
                    video_bit_depth=video_bit_depth,
                    image_sequence=image_sequence,
                    sequence_fps=sequence_fps,
                    crf=crf,
                    output_scale=output_scale,
                    external_ffmpeg=user_ffmpeg,
                ),
                self.engine,
                self.cancel_event,
                progress_cb=lambda done, total, elapsed, _remaining: self.reporter.emit(
                    "progress",
                    input_path=str(source),
                    completed=done,
                    total=total,
                    percentage=(done / total * 100.0) if total else None,
                    elapsed_seconds=round(elapsed, 4),
                ),
            )
            elapsed = result.elapsed_seconds
            video_notes = " ".join(self.engine.take_notes())
            video_duration = float(getattr(result, "output_duration_seconds", 0.0) or 0.0)
        else:
            video_notes = ""
            video_duration = 0.0
            import numpy as np
            import torch

            from localsr.core.image_io import ImageManager
            from localsr.core.output_writer import OutputWriter

            if output_format == "dng":
                require_dng_source(source)
            wide = output_format == "dng"
            manager = ImageManager()
            image_data = manager.load(str(source), bit_depth=16 if wide else 8)
            if model_info.architecture == "DDColor":
                # A grey source is saved as luma only; the colour model's whole output is chroma.
                manager.grayscale = False
            writer = None
            try:
                if output_scale == 1 and native_scale > 1:
                    if wide:
                        pixels = (
                            image_data["tensor"]
                            .clamp(0, 1)
                            .mul(65535)
                            .round()
                            .to(torch.int32)
                            .numpy()
                            .astype(np.uint16)
                        )
                    else:
                        pixels = image_data["tensor"].clamp(0, 1).mul(255).round().byte().numpy()
                    writer = OutputWriter(
                        pixels.shape,
                        dtype=pixels.dtype,
                        temporary_directory=str(default_work_directory()),
                    )
                    writer.mmap[:] = pixels
                    writer.mmap.flush()
                    save_scale = 1
                else:
                    writer = self.engine.process_image(
                        img_data=image_data,
                        model_info=model_info,
                        model_path=model_path,
                        device_str=device,
                        precision_str=precision,
                        tile_size=tile_size,
                        halo=halo,
                        cancel_event=self.cancel_event,
                        progress_callback=lambda done, total, active: self.reporter.emit(
                            "progress",
                            input_path=str(source),
                            completed=done,
                            total=total,
                            percentage=done / max(1, total) * 100.0,
                            active_tile_size=active,
                        ),
                        safe_memory=True,
                        temporary_directory=str(default_work_directory()),
                        **({"output_bit_depth": 16} if wide else {}),
                    )
                    save_scale = native_scale
                if self.cancel_event.is_set():
                    raise InterruptedError("processing cancelled")
                manager.save(
                    writer,
                    str(output),
                    format=output_format,
                    quality=jpeg_quality,
                    preserve_metadata=preserve_metadata,
                    icc_profile=image_data.get("icc_profile"),
                    safe_exif=image_data.get("safe_exif", {}),
                    scale=save_scale,
                    output_scale=output_scale,
                    **({"output_bit_depth": 16, "raw_source": str(source)} if wide else {}),
                )
            finally:
                if writer is not None:
                    writer.cleanup()
            elapsed = time.monotonic() - started

        result_data = {
            "input_path": str(source),
            "output_path": str(output),
            "model_id": model_id,
            "device": device,
            "scale": output_scale,
            "elapsed_seconds": round(elapsed, 4),
        }
        if video_duration > 0.0:
            result_data["output_duration_seconds"] = round(video_duration, 4)
        if video_notes:
            result_data["notes"] = video_notes
        self.reporter.emit("job_completed", **result_data)
        return result_data

    def benchmark(self, device: str) -> dict[str, object]:
        from localsr.core.benchmark import run_benchmark

        model, model_path = _trusted_model(WORKLOAD_MODEL_ID)
        model_info = self.adapter.inspect(model_path)
        result = run_benchmark(
            engine=self.engine,
            model_info=model_info,
            model_path=model_path,
            model_name=model.name,
            device=device,
            cancel_event=self.cancel_event,
            progress_callback=lambda done, total: self.reporter.emit(
                "benchmark_progress", completed=done, total=total, percentage=done / total * 100
            ),
        ).to_dict()
        self.reporter.emit("benchmark_completed", result=result)
        return result


@contextmanager
def cancellation_signals(cancel_event: threading.Event) -> Iterator[None]:
    previous: dict[int, object] = {}

    def cancel(_signal: int, _frame: object) -> None:
        cancel_event.set()

    if threading.current_thread() is threading.main_thread():
        for number in (signal.SIGINT, signal.SIGTERM):
            previous[number] = signal.getsignal(number)
            signal.signal(number, cancel)
    try:
        yield
    finally:
        for number, handler in previous.items():
            signal.signal(number, handler)


def _add_processing_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--output", required=True, type=Path, help="Output directory.")
    parser.add_argument("--model", default=WORKLOAD_MODEL_ID, choices=sorted(CATALOG_BY_ID))
    parser.add_argument("--device", default="auto", help="auto, cpu, mps, cuda:0, or xpu:0.")
    parser.add_argument("--scale", type=int, default=4)
    parser.add_argument(
        "--format", choices=["png", "jpg", "tif", "webp", "heic", "dng"], default="png"
    )
    parser.add_argument(
        "--video-container", choices=["mp4", "mkv", "mov", "sequence"], default="mp4"
    )
    parser.add_argument(
        "--video-codec",
        choices=["av1", "vp9", "ffv1", "h264", "hevc", "prores", "prores_hq", "png16", "tiff16"],
        default="av1",
        help="HEVC Main 10 and ProRes 422 HQ use macOS codecs or an installed FFmpeg.",
    )
    parser.add_argument("--video-bit-depth", choices=[8, 10], type=int, default=8)
    parser.add_argument(
        "--external-ffmpeg",
        default="",
        help="A specific FFmpeg build; one installed on this computer is found anyway.",
    )
    parser.add_argument("--tile-size", type=int, default=256)
    parser.add_argument("--halo", type=int, default=16)
    parser.add_argument("--precision", choices=["fp32", "fp16"], default="fp32")
    parser.add_argument("--no-metadata", action="store_true")
    parser.add_argument("--jpeg-quality", type=int, default=98)
    parser.add_argument("--crf", type=int, default=18)
    parser.add_argument(
        "--accept-model-terms",
        action="store_true",
        help="Confirm you have reviewed and accepted the selected model's license terms.",
    )
    parser.add_argument("--json", action="store_true", help="Emit newline-delimited JSON events.")


def build_automation_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="localsr", description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    process_parser = subparsers.add_parser("process", help="Process one or more media files.")
    process_parser.add_argument("files", nargs="+", type=Path)
    _add_processing_options(process_parser)
    process_parser.add_argument(
        "--image-sequence",
        action="store_true",
        help="Treat each input as a sequence folder or first numbered frame.",
    )
    process_parser.add_argument(
        "--sequence-fps",
        type=float,
        help="Override the sequence sidecar or default frame rate of 24.",
    )

    benchmark_parser = subparsers.add_parser("benchmark", help="Run localsr-benchmark-v1.")
    benchmark_parser.add_argument("--device", default="auto")
    benchmark_parser.add_argument("--json", action="store_true")

    watch_parser = subparsers.add_parser("watch", help="Process stable files added to a folder.")
    watch_parser.add_argument("folder", type=Path)
    _add_processing_options(watch_parser)
    watch_parser.add_argument("--state-file", type=Path)
    watch_parser.add_argument("--stable-seconds", type=float, default=2.0)
    watch_parser.add_argument("--poll-seconds", type=float, default=1.0)
    watch_parser.add_argument("--once", action="store_true", help="Exit after the current scan.")
    return parser


def _processing_kwargs(args: argparse.Namespace, device: str) -> dict[str, object]:
    return {
        "model_id": args.model,
        "device": device,
        "output_scale": args.scale,
        "output_format": args.format,
        "video_container": args.video_container,
        "video_codec": args.video_codec,
        "video_bit_depth": args.video_bit_depth,
        "image_sequence": getattr(args, "image_sequence", False),
        "sequence_fps": getattr(args, "sequence_fps", None),
        "external_ffmpeg": args.external_ffmpeg,
        "tile_size": args.tile_size,
        "halo": args.halo,
        "precision": args.precision,
        "preserve_metadata": not args.no_metadata,
        "jpeg_quality": args.jpeg_quality,
        "crf": args.crf,
        "accepted_terms": bool(getattr(args, "accept_model_terms", False)),
    }


def _watch(
    args: argparse.Namespace,
    runner: AutomationRunner,
    device: str,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleeper: Callable[[float], None] | None = None,
) -> int:
    # A signal sets the cancel event; waiting on it ends the poll pause at once, where
    # time.sleep would resume and finish the whole pause.
    sleeper = sleeper or runner.cancel_event.wait
    input_directory = args.folder.resolve(strict=True)
    if not input_directory.is_dir():
        raise AutomationError(f"Watch path is not a directory: {input_directory}")
    args.output.mkdir(parents=True, exist_ok=True)
    output_directory = args.output.resolve(strict=True)
    # LocalSR's own output is never watched, so such a folder would hide every input.
    if output_directory == input_directory or output_directory in input_directory.parents:
        raise AutomationError(
            "The output folder must not be the watched folder or a folder that holds it. "
            "Choose another folder, or one inside the watched folder."
        )
    state_file = args.state_file or output_directory / ".localsr-watch-state.json"
    ledger = WatchLedger(state_file)
    observations: dict[Path, StableObservation] = {}
    # A file that failed is tried again only once it changes, not on every poll.
    failed_once: dict[Path, FileFingerprint] = {}
    runner.reporter.emit(
        "watch_started",
        folder=str(input_directory),
        output_directory=str(output_directory),
        state_file=str(state_file),
    )
    while not runner.cancel_event.is_set():
        files = discover_watch_files(input_directory, output_directory)
        candidates = stable_watch_candidates(
            files,
            ledger=ledger,
            observations=observations,
            stable_seconds=max(0.0, args.stable_seconds),
            now=clock(),
        )
        for path, fingerprint in candidates:
            if runner.cancel_event.is_set():
                break
            if failed_once.get(path) == fingerprint:
                observations.pop(path, None)
                continue
            try:
                runner.process(path, output_directory, **_processing_kwargs(args, device))
            except InterruptedError:
                runner.cancel_event.set()
                runner.reporter.emit(
                    "cancelled",
                    input_path=str(path),
                    message="LocalSR watch processing was cancelled.",
                )
                break
            except Exception as error:  # noqa: BLE001
                runner.reporter.emit(
                    "job_failed", input_path=str(path), error=str(error), message=str(error)
                )
                observations.pop(path, None)
                failed_once[path] = fingerprint
                continue
            ledger.mark_completed(path, fingerprint)
            observations.pop(path, None)
        if args.once:
            pending = []
            for path in files:
                if path in failed_once:
                    continue
                try:
                    completed = ledger.is_completed(path, FileFingerprint.from_path(path))
                except OSError:
                    continue
                if not completed:
                    pending.append(path)
            if not pending:
                break
        sleeper(max(0.1, args.poll_seconds))
    runner.reporter.emit("watch_stopped", cancelled=runner.cancel_event.is_set())
    if runner.cancel_event.is_set():
        return 130
    return 1 if args.once and failed_once else 0


def run_automation_cli(argv: list[str]) -> int:
    args = build_automation_parser().parse_args(argv)
    reporter = Reporter(bool(args.json))
    cancel_event = threading.Event()
    runner = AutomationRunner(reporter, cancel_event)
    try:
        _validate_automation_args(args)
        with cancellation_signals(cancel_event):
            device = select_device(args.device)
            if args.command == "benchmark":
                runner.benchmark(device)
            elif args.command == "process":
                failed = False
                for source in args.files:
                    if cancel_event.is_set():
                        break
                    try:
                        runner.process(source, args.output, **_processing_kwargs(args, device))
                    except InterruptedError:
                        cancel_event.set()
                        reporter.emit("cancelled", message="LocalSR processing was cancelled.")
                        break
                    except Exception as error:  # noqa: BLE001 - isolate each requested input
                        failed = True
                        reporter.emit(
                            "job_failed",
                            input_path=str(source),
                            error=str(error),
                            message=str(error),
                        )
                if cancel_event.is_set():
                    return 130
                if failed:
                    return 1
            elif args.command == "watch":
                return _watch(args, runner, device)
        return 130 if cancel_event.is_set() else 0
    except (AutomationError, FileNotFoundError, ValueError, OSError) as error:
        reporter.emit("error", error=str(error), message=str(error))
        return 2
    except InterruptedError:
        reporter.emit("cancelled", message="LocalSR processing was cancelled.")
        return 130
    except Exception as error:  # noqa: BLE001 - CLI must return a machine-readable failure
        reporter.emit("error", error=str(error), message=f"LocalSR failed: {error}")
        return 1
    finally:
        runner.close()


def _validate_automation_args(args: argparse.Namespace) -> None:
    if args.command == "benchmark":
        return
    selected_model = CATALOG_BY_ID.get(getattr(args, "model", ""))
    if (
        selected_model is not None
        and getattr(selected_model, "terms_acceptance_required", False)
        and not getattr(args, "accept_model_terms", False)
    ):
        raise AutomationError(
            f"{selected_model.name} requires license acceptance ({selected_model.license_name}). "
            "Review its terms and pass --accept-model-terms to use it."
        )
    if args.scale < 1 or args.tile_size < 16 or args.halo < 0:
        raise AutomationError("Scale, tile size, and halo values are out of range.")
    if not 1 <= args.jpeg_quality <= 100 or not 0 <= args.crf <= 51:
        raise AutomationError("Image or video quality is out of range.")
    from localsr.core.media_codecs import validate_output

    try:
        validate_output(
            args.video_codec, args.video_container, video_bit_depth=args.video_bit_depth
        )
    except ValueError as error:
        raise AutomationError(str(error)) from error
    if args.format == "heic" and sys.platform != "darwin":
        raise AutomationError("HEIC output needs macOS, which provides the HEIC encoder.")
    if (
        args.video_container == "mov"
        and args.video_codec != "prores_hq"
        and args.video_bit_depth == 8
    ):
        from localsr.core.media_bridge import MACOS_ONLY_MESSAGE, system_codecs_available

        if not system_codecs_available():
            raise AutomationError(MACOS_ONLY_MESSAGE)
    elif args.video_codec in {"h264", "hevc"} and not args.external_ffmpeg:
        from localsr.core.media_bridge import implicit_user_ffmpeg, system_codecs_available

        if not system_codecs_available() and implicit_user_ffmpeg() is None:
            raise AutomationError(
                "No FFmpeg was found on this computer for H.264/HEVC export. Install FFmpeg, "
                "or pass --external-ffmpeg with the path of one."
            )
    sequence_fps = getattr(args, "sequence_fps", None)
    if sequence_fps is not None and (
        not args.image_sequence or not math.isfinite(sequence_fps) or not 0 < sequence_fps <= 1000
    ):
        raise AutomationError(
            "--sequence-fps requires --image-sequence and a rate above 0 and at most 1000."
        )
    if args.command == "watch":
        if (
            not math.isfinite(args.stable_seconds)
            or args.stable_seconds < 0
            or not math.isfinite(args.poll_seconds)
            or args.poll_seconds <= 0
        ):
            raise AutomationError("Watch timing values must be finite and non-negative.")
