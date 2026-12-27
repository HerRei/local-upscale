"""The Live ×2 (Labs) video job: decode -> Neural Engine -> encoder, streamed.

The temporal path reads a chunk, runs it and encodes it in turn; the live mode keeps the three
stages busy at once (core/live_video.py) so a 720p clip runs about as fast as it plays. The
source's audio and subtitles are passed through by the encoder, as on every other route.
"""

from __future__ import annotations

import contextlib
import math
import threading
import time
from pathlib import Path
from typing import Any

from localsr.core.live_video import (
    ENGINE_KIND,
    LiveUpscaler,
    LiveVideoUnavailable,
    checkpoint_in,
    program_shape,
    runtime_issue,
    stream,
    too_large_message,
)

# Progress messages at most this often; the last frame always reports.
PROGRESS_SECONDS = 0.25

HIGH_DEPTH_REFUSAL = "Live ×2 writes 8-bit SDR video: choose an 8-bit format under Advanced."
HDR_REFUSAL = "Live ×2 works on SDR video. Choose another video model for HDR."
FPS_REFUSAL = "Live ×2 keeps the source's frame rate. Turn the frame-rate override off."


def refusal(data: dict[str, Any]) -> str | None:
    """Why the live mode refuses this request before it reads anything, or None."""
    if issue := runtime_issue():
        return issue
    if (
        data.get("video_bit_depth") == 10
        or data.get("video_codec") == "prores_hq"
        or data.get("container") == "sequence"
    ):
        return HIGH_DEPTH_REFUSAL
    if data.get("hdr_mode") == "preserve":
        return HDR_REFUSAL
    if data.get("fps") is not None:
        return FPS_REFUSAL
    if str(data.get("interpolation") or "off") != "off":
        return (
            "Frame interpolation works with the frame-by-frame engine in this version. "
            "Choose Frame-by-frame or turn interpolation off."
        )
    return None


def run_live_video_job(server, job_id: str, data: dict[str, Any], *, upscaler_factory=None):
    """Run one Live ×2 video job on ``server`` (a WorkerServer), reporting like the temporal path."""
    import localsr.worker.server as server_module
    from localsr.core.image_sequence import open_sequence
    from localsr.core.media_bridge import decodable_source, load_media_bridge, validate_export
    from localsr.core.media_codecs import validate_output
    from localsr.protocol.messages import VideoStageProgress

    send = server_module.send_message
    if reason := refusal(data):
        raise ValueError(reason)
    external = load_media_bridge(data.get("external_ffmpeg"))
    container = str(data.get("container", "mp4"))
    video_codec = str(data.get("video_codec", "av1"))
    validate_output(video_codec, container)
    validate_export(external, video_codec, container)
    source = str(data["video_path"])
    original_source = source
    if data.get("image_sequence") or Path(source).is_dir():
        source = open_sequence(source, data.get("sequence_fps"))
    with decodable_source(
        source,
        ffmpeg=external,
        temporary_directory=server_module._video_scratch_directory(data),
        cancel_event=server.cancel_event,
        output_container=container,
        on_convert=lambda: send(VideoStageProgress(job_id=job_id, stage="external_decode")),
        # Clean up audio reads the sound, as the temporal path does; otherwise it is copied.
        decode_audio=bool(data.get("audio_denoise")),
        stream_video=True,
    ) as (frame_source, audio_source):
        return _run(
            server,
            job_id,
            {
                **data,
                "video_path": frame_source,
                "audio_path": audio_source,
                "_original_video_path": original_source if isinstance(source, str) else None,
                "_external_ffmpeg": external,
                "image_sequence": not isinstance(source, str),
            },
            upscaler_factory or LiveUpscaler,
        )


def _run(server, job_id, data, upscaler_factory):
    import localsr.core.video_io as video_io
    import localsr.worker.server as server_module
    from localsr.core.disk_space import require_video_room
    from localsr.core.eta import RemainingTime
    from localsr.protocol.messages import (
        EngineStatus,
        JobCancelled,
        LogMessage,
        VideoFrameCompleted,
        VideoFrameStarted,
        VideoJobCompleted,
        VideoStageProgress,
    )

    send = server_module.send_message
    cancel_event = server.cancel_event
    video_path = data["video_path"]
    output_path = str(data["output_video_path"])
    probe = video_io.probe_video(video_path)
    if program_shape(probe.width, probe.height) is None:
        raise ValueError(too_large_message(probe.width, probe.height))
    if probe.hdr_format and data.get("hdr_mode") != "tone_map":
        raise ValueError(
            "Live ×2 works on SDR video. Choose HDR to SDR under Advanced, or another model."
        )
    fps = probe.fps or 25.0
    if not math.isfinite(float(fps)) or float(fps) <= 0:
        fps = 25.0
    total_frames = video_io.selected_frame_count(
        probe.frame_count, data.get("start_frame"), data.get("end_frame")
    )
    out_width, out_height = probe.width * 2, probe.height * 2
    whole_clip = data.get("start_frame") is None and data.get("end_frame") is None
    audio_source = (
        data.get("audio_path")
        if data.get("image_sequence")
        else (data.get("audio_path") or video_path)
    )
    # The same routes encode_video takes below: a whole 8-bit clip streams to the system
    # encoder and writes no master, so its room must not count one.
    require_video_room(
        data,
        out_width,
        out_height,
        total_frames,
        master=video_io.needs_lossless_master(
            data.get("_external_ffmpeg"),
            str(data.get("video_codec", "av1")),
            str(data.get("container", "mp4")),
            "",
            8,
            out_width,
            out_height,
            whole_clip,
            audio_source=audio_source,
            fps=float(fps),
        ),
    )
    started_at = time.monotonic()
    state = {"done": 0, "reported": 0.0, "remaining": 0.0}
    remaining_time = (
        RemainingTime(float(total_frames), min_intervals=4) if total_frames > 0 else None
    )

    def report(stage: str, completed: int = 0, total: int = 0) -> None:
        send(
            VideoStageProgress(
                job_id=job_id,
                stage=stage,
                completed=completed,
                total=total,
                frame_index=state["done"],
                total_frames=int(total_frames),
                elapsed_seconds=time.monotonic() - started_at,
                frames_processed=state["done"],
                estimated_remaining_seconds=state["remaining"],
            )
        )

    send(VideoStageProgress(job_id=job_id, stage="verifying_model"))
    bundle = server._verify_temporal_bundle(data, job_id)
    # Clean up audio runs first, as on the temporal path, and its model is let go before
    # the Neural Engine program loads.
    from localsr.core.audio_denoise import cleaned_audio_source

    clean_audio = bool(data.get("audio_denoise")) and probe.has_audio and bool(audio_source)
    audio_denoiser = server._audio_denoiser(job_id, data) if clean_audio else None
    with cleaned_audio_source(
        audio_source,
        enabled=clean_audio,
        bundle_dir=data.get("audio_denoise_bundle_dir"),
        denoiser=audio_denoiser,
        temporary_directory=server_module._video_scratch_directory(data),
        output_video_path=output_path,
        cancel_event=cancel_event,
        stage_cb=lambda stage, *counts: report(stage, *counts),
        progress_cb=lambda done, total, *_times: report("audio_denoise", int(done), int(total)),
    ) as (effective_audio_source, reencode_audio):
        audio_denoiser = None  # noqa: F841 - releases its ONNX session
        report("loading_model")
        shape = program_shape(probe.width, probe.height)
        try:
            upscaler = upscaler_factory(
                checkpoint_in(bundle),
                shape,
                expected_frames=max(1, int(total_frames)),
                cancel_event=cancel_event,
                status_callback=lambda message: send(EngineStatus(job_id=job_id, message=message)),
            )
        except LiveVideoUnavailable as error:
            raise ValueError(str(error)) from error
        preview_encoder, source_encoder = server._create_video_preview_encoders(job_id, data)
        export_notes: list[str] = []
        if video_io.source_has_alpha(video_path, image_sequence=bool(data.get("image_sequence"))):
            export_notes.append(video_io.VIDEO_ALPHA_NOTE)
        decoded = video_io.decode_timed_frames(
            video_path,
            data.get("start_frame"),
            data.get("end_frame"),
            cancel_event,
            hdr_mode=str(data.get("hdr_mode", "reject")),
        )

        def counted(frames):
            for frame in frames:
                index = state["done"]
                if index == 0:
                    send(
                        VideoFrameStarted(
                            job_id=job_id, frame_index=0, total_frames=int(total_frames)
                        )
                    )
                state["done"] = index + 1
                now = time.monotonic()
                last = total_frames > 0 and state["done"] >= total_frames
                if remaining_time is not None:
                    remaining_time.update(now, float(state["done"]))
                    state["remaining"] = float(remaining_time.remaining() or 0.0)
                preview_encoder.submit(
                    job_id=job_id,
                    preview_kind="video",
                    pixels=frame.rgb,
                    force=last,
                    output_width=int(frame.rgb.shape[1]),
                    output_height=int(frame.rgb.shape[0]),
                    image_width=int(frame.rgb.shape[1]),
                    image_height=int(frame.rgb.shape[0]),
                    frame_index=index,
                )
                if last or now - state["reported"] >= PROGRESS_SECONDS:
                    state["reported"] = now
                    send(
                        VideoFrameCompleted(
                            job_id=job_id,
                            frame_index=index,
                            total_frames=int(total_frames),
                            frames_processed=state["done"],
                            elapsed_seconds=float(now - started_at),
                            estimated_remaining_seconds=state["remaining"],
                            jpeg_base64="",
                        )
                    )
                yield frame

        def sources(frames):
            # The window shows the job's first source frame beside its upscaled frames.
            first = True
            for frame in frames:
                if first:
                    first = False
                    source_encoder.submit(
                        job_id=job_id,
                        preview_kind="source_video",
                        frame_index=0,
                        pixels=frame.rgb,
                        force=True,
                    )
                yield frame

        published = False
        written_path = None
        stage_stop = threading.Event()

        class _StageCancel:
            @staticmethod
            def is_set() -> bool:
                return stage_stop.is_set() or cancel_event.is_set()

        def warn_fn(message: str) -> None:
            send(LogMessage(level="warning", message=message))

        resolved_subtitle_source = video_io.resolve_job_subtitles(
            data.get("_original_video_path")
            or (video_path.path if hasattr(video_path, "path") else video_path),
            effective_audio_source,
            audio_source,
            keep_streams=True,
            reencode_audio=reencode_audio,
            external_ffmpeg=data.get("_external_ffmpeg"),
            container=str(data.get("container", "mp4")),
            note_callback=export_notes.append,
            warning_callback=warn_fn,
        )
        upscaled = stream(sources(decoded), upscaler, cancel_event=_StageCancel())
        try:
            written_path = video_io.encode_video(
                counted(upscaled),
                output_path,
                fps=float(fps),
                container_format=str(data.get("container", "mp4")),
                video_codec=str(data.get("video_codec", "av1")),
                automatic_codec=bool(data.get("_automatic_codec", False)),
                note_callback=export_notes.append,
                crf=int(data.get("crf", 18)),
                width=int(out_width),
                height=int(out_height),
                audio_source=effective_audio_source,
                subtitle_source=resolved_subtitle_source,
                reencode_audio=reencode_audio,
                preserve_timing=True,
                cancel_event=cancel_event,
                warning_callback=warn_fn,
                sdr_bt709=bool(probe.hdr_format and data.get("hdr_mode") == "tone_map"),
                sdr_color=probe.color if not probe.hdr_format else None,
                temporary_directory=server_module._video_scratch_directory(data),
                external_ffmpeg=data.get("_external_ffmpeg"),
                stage_callback=lambda stage: report(stage),
                stream_to_system=True,
                whole_clip=whole_clip,
                keep_partial=lambda: server._keep_partial_for_job(job_id),
                compute_device="mps",
            )
            published = True
        except InterruptedError:
            # Report the stop only after the decoder, encoder and model are released below.
            cancel_event.set()
        finally:
            # Signal both producer stages to stop before joining them via close().
            stage_stop.set()
            # The stages first: closing them joins their threads, so the decoder is no longer
            # being read when it closes (else "generator already executing" replaces the error).
            upscaled.close()
            with contextlib.suppress(ValueError):
                decoded.close()
            preview_encoder.close()
            source_encoder.close()
            if callable(close := getattr(upscaler, "close", None)):
                close()
        if cancel_event.is_set() and not published:
            send(JobCancelled(job_id=job_id))
            return
        elapsed = time.monotonic() - started_at
        partial = video_io.is_partial_output(written_path, output_path)
        final_path = str(written_path) if partial else output_path
        output_seconds = kept_seconds = 0.0
        kept_frames = 0
        if final_path and Path(final_path).is_file():
            output_seconds = video_io.written_seconds(final_path)
            if partial:
                kept_seconds = output_seconds
                kept_frames = video_io.count_video_frames(final_path)
        unit = getattr(upscaler, "unit", None)
        if unit is not None or state["done"]:
            send(
                LogMessage(
                    level="info",
                    message=(
                        f"Live ×2: {state['done']} frames in {elapsed:.1f} s "
                        f"({state['done'] / max(elapsed, 1e-6):.1f} fps)"
                    ),
                )
            )
        send(
            VideoJobCompleted(
                job_id=job_id,
                output_path=final_path,
                partial=partial,
                kept_seconds=kept_seconds,
                kept_frames=kept_frames,
                output_duration_seconds=output_seconds,
                frames_processed=state["done"],
                elapsed_seconds=float(elapsed),
                inference_seconds=float(elapsed),
                notes=" ".join(export_notes),
            )
        )


__all__ = ["ENGINE_KIND", "refusal", "run_live_video_job"]
