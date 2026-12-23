"""Measure a Live ×2 (Labs) video job end to end on this Mac: decode, Neural Engine, encoder.

Runs the worker's own live job (worker/live_job.py) on a real clip with the real checkpoint and
the export the user would pick (HEVC or H.264 go to the system's hardware encoder), and prints
one JSON line: frames, wall time, mean fps, fps per 10 s window, and what the output holds.

    PYTHONPATH=src python scripts/live_video_bench.py --clip clip_720p.mp4 \\
        --checkpoint 2xLocalSRLive_PULSE-32x4.safetensors --codec hevc --out /tmp/live.mp4
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--clip", required=True)
    parser.add_argument("--checkpoint", required=True)
    parser.add_argument("--codec", default="hevc", help="hevc, h264, av1 or auto")
    parser.add_argument("--out", required=True)
    parser.add_argument("--window", type=float, default=10.0)
    args = parser.parse_args()

    import av

    import localsr.worker.server as server_module
    from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
    from localsr.worker import live_job
    from localsr.worker.server import WorkerServer

    model = VIDEO_CATALOG_BY_ID["localsr_live_x2_v1"]
    digest = hashlib.sha256(Path(args.checkpoint).read_bytes()).hexdigest()
    if digest != model.files[0].sha256:
        print(f"checkpoint sha256 {digest} is not the catalog's", file=sys.stderr)
        return 2
    bundle = Path(tempfile.mkdtemp(prefix="live-bundle-"))
    shutil.copy(args.checkpoint, bundle / model.files[0].filename)
    out = Path(args.out)
    out.unlink(missing_ok=True)

    progress: list[tuple[float, int]] = []
    notes: list[str] = []

    def record(message) -> None:
        data = json.loads(message.to_json())
        if data["type"] == "video_frame_completed":
            progress.append((data["data"]["elapsed_seconds"], data["data"]["frames_processed"]))
        elif data["type"] in {"log_message", "engine_status", "video_job_completed"}:
            notes.append(json.dumps(data["data"])[:300])

    server_module.send_message = record
    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        _emit_live_preview=lambda _packet: None,
        _keep_partial_for_job=lambda _job: False,
        _verify_temporal_bundle=lambda data, job_id="": bundle,
    )
    worker._create_video_preview_encoders = lambda job_id, data: (
        WorkerServer._create_video_preview_encoders(worker, job_id, data)
    )
    request = {
        "video_path": args.clip,
        "output_video_path": str(out),
        "model_kind": "live_ane",
        "video_model_id": model.model_id,
        "bundle_dir": str(bundle),
        "video_codec": args.codec,
        "container": "mp4",
        "preview_enabled": True,
        "device": "mps",
    }
    if args.codec == "auto":
        from localsr.core.media_bridge import automatic_video_codec, load_media_bridge

        request["video_codec"] = automatic_video_codec(load_media_bridge(None), "mp4", "reject", 8)
        request["_automatic_codec"] = True
    started = time.monotonic()
    live_job.run_live_video_job(worker, "bench", request)
    wall = time.monotonic() - started
    shutil.rmtree(bundle, ignore_errors=True)

    windows = []
    edge, base_frames = args.window, 0
    for elapsed, frames in progress:
        if elapsed >= edge:
            windows.append(round((frames - base_frames) / args.window, 2))
            base_frames, edge = frames, edge + args.window
    # Sustained rate: from the first upscaled frame to the last, so model load is left out.
    sustained = None
    if len(progress) >= 2 and progress[-1][0] > progress[0][0]:
        sustained = round(
            (progress[-1][1] - progress[0][1]) / (progress[-1][0] - progress[0][0]), 2
        )
    frames = progress[-1][1] if progress else 0
    job_seconds = progress[-1][0] if progress else wall
    with av.open(str(out)) as result:
        video = result.streams.video[0]
        summary = {
            "width": video.width,
            "height": video.height,
            "codec": video.codec_context.name,
            "audio_streams": len(result.streams.audio),
            "duration": float(result.duration or 0) / 1e6,
        }
    print(
        json.dumps(
            {
                "clip": Path(args.clip).name,
                "export": request["video_codec"],
                "frames": frames,
                "job_seconds": round(job_seconds, 2),
                "wall_seconds_with_load_and_mux": round(wall, 2),
                "fps_mean": round(frames / job_seconds, 2) if job_seconds else None,
                "fps_sustained": sustained,
                "first_frame_seconds": round(progress[0][0], 2) if progress else None,
                "fps_windows": windows,
                "output": summary,
                "notes": notes[-4:],
            }
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
