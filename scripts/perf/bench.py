#!/usr/bin/env python3
"""LocalSR 0.8.0 benchmark harness with real catalog weights and deterministic inputs."""

from __future__ import annotations

import argparse
import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PERF_DIR = Path(__file__).resolve().parent
if str(PERF_DIR) not in sys.path:
    sys.path.insert(0, str(PERF_DIR))

import common  # noqa: E402


@dataclass(frozen=True)
class ScenarioSpec:
    name: str
    kind: str
    description: str
    model_alias: str | None = None
    scale: int = 1
    safe_memory: bool = True
    media_key: str | None = None
    bit_depth: int = 8
    output_format: str = "png"


def _child_peak_rss() -> int:
    """Peak resident memory of finished child processes (bytes on macOS, KiB on Linux); 0 where unsupported."""
    try:
        import resource  # POSIX only; this harness also has to import on Windows
    except ImportError:
        return 0
    return resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss


def _build_scenarios() -> dict[str, ScenarioSpec]:
    specs: dict[str, ScenarioSpec] = {}

    def add(spec: ScenarioSpec) -> None:
        specs[spec.name] = spec

    # Photo x2 / x4 (and x1 for 1x restoration/face models) with safe_memory on/off.
    photo_matrix = [
        ("compact_x2", "compact_x2", [2]),
        ("compact_x4", "compact_x4", [2, 4]),
        ("span", "span_x4", [2, 4]),
        ("realesrgan_x4", "realesrgan_x4", [2, 4]),
        ("nafnet", "nafnet", [1]),
        ("face", "face", [1]),
    ]
    for model_label, alias, scales in photo_matrix:
        for scale in scales:
            for safe in (True, False):
                suffix = "safe" if safe else "unsafe"
                add(
                    ScenarioSpec(
                        name=f"photo_x{scale}_{model_label}_{suffix}",
                        kind="photo",
                        description=(f"12 MP photo x{scale} with {alias} (safe_memory={safe})"),
                        model_alias=alias,
                        scale=scale,
                        safe_memory=safe,
                        media_key="photo_12mp",
                    )
                )

    # Canonical default-safe photo aliases (including 24 MP option).
    add(
        ScenarioSpec(
            name="photo_x4_span",
            kind="photo",
            description="12 MP photo x4 with span_x4 (safe_memory=True)",
            model_alias="span_x4",
            scale=4,
            safe_memory=True,
            media_key="photo_12mp",
        )
    )
    add(
        ScenarioSpec(
            name="photo_24mp_x4_span_safe",
            kind="photo",
            description="24 MP photo x4 with span_x4 (safe_memory=True)",
            model_alias="span_x4",
            scale=4,
            safe_memory=True,
            media_key="photo_24mp",
        )
    )
    add(
        ScenarioSpec(
            name="photo_24mp_x4_span_unsafe",
            kind="photo",
            description="24 MP photo x4 with span_x4 (safe_memory=False)",
            model_alias="span_x4",
            scale=4,
            safe_memory=False,
            media_key="photo_24mp",
        )
    )

    # Export and completion preview scenarios.
    add(
        ScenarioSpec(
            name="export_tiff16",
            kind="photo",
            description="12 MP 16-bit TIFF export via compact_x4 x4 (bit_depth=16)",
            model_alias="compact_x4",
            scale=4,
            safe_memory=True,
            media_key="photo_12mp",
            bit_depth=16,
            output_format="tiff",
        )
    )
    add(
        ScenarioSpec(
            name="export_png_24mp_x4",
            kind="photo",
            description="24 MP x4 (384 MP) PNG export via compact_x4",
            model_alias="compact_x4",
            scale=4,
            safe_memory=False,
            media_key="photo_24mp",
            bit_depth=8,
            output_format="png",
        )
    )
    add(
        ScenarioSpec(
            name="completion_preview_large",
            kind="preview",
            description="Completion preview (max 2048 px) of a 384 MP PNG result",
        )
    )

    # Video x2 frame-by-frame per upscaler model on 720p and 1080p 10 s clips.
    video_models = [
        ("compact_x2", "compact_x2"),
        ("compact_x4", "compact_x4"),
        ("span", "span_x4"),
        ("realesrgan_x4", "realesrgan_x4"),
    ]
    for model_label, alias in video_models:
        for res in ("720p", "1080p"):
            for safe in (True, False):
                suffix = "safe" if safe else "unsafe"
                add(
                    ScenarioSpec(
                        name=f"video_x2_{model_label}_{res}_{suffix}",
                        kind="video",
                        description=f"{res} 10s video x2 with {alias} (safe_memory={safe})",
                        model_alias=alias,
                        scale=2,
                        safe_memory=safe,
                        media_key=f"clip_{res}",
                    )
                )
            add(
                ScenarioSpec(
                    name=f"video_x2_{model_label}_{res}",
                    kind="video",
                    description=f"{res} 10s video x2 with {alias} (safe_memory=True)",
                    model_alias=alias,
                    scale=2,
                    safe_memory=True,
                    media_key=f"clip_{res}",
                )
            )

    # Canonical alias for "video x2 Compact 720p/1080p" (uses PULSE Compact x4 at output_scale=2).
    add(
        ScenarioSpec(
            name="video_x2_compact_720p",
            kind="video",
            description="720p 10s video x2 with compact_x4 (LocalSR Photo S Compact, safe_memory=True)",
            model_alias="compact_x4",
            scale=2,
            safe_memory=True,
            media_key="clip_720p",
        )
    )
    add(
        ScenarioSpec(
            name="video_x2_compact_1080p",
            kind="video",
            description="1080p 10s video x2 with compact_x4 (LocalSR Photo S Compact, safe_memory=True)",
            model_alias="compact_x4",
            scale=2,
            safe_memory=True,
            media_key="clip_1080p",
        )
    )

    # Startup, memory snapshot, and Rust host calls.
    add(
        ScenarioSpec(
            name="startup_source",
            kind="startup_source",
            description="Python source worker start -> worker_ready -> engine_info -> capabilities_info",
        )
    )
    add(
        ScenarioSpec(
            name="startup_frozen",
            kind="startup_frozen",
            description="Frozen worker (--engine) start -> worker_ready -> engine_info -> capabilities_info",
        )
    )
    add(
        ScenarioSpec(
            name="memory_snapshot",
            kind="memory_snapshot",
            description="get_memory_snapshot(device) latency over 20 calls",
        )
    )
    add(
        ScenarioSpec(
            name="host_calls",
            kind="host_calls",
            description="Rust host release timings (AppState, SQLite, preview_cache, repair_mask, tray, pipe)",
        )
    )
    return specs


SCENARIOS = _build_scenarios()


def _resolve_device(requested: str) -> str:
    import torch

    if requested != "auto":
        return requested
    if torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _precision_for_device(device: str, bit_depth: int = 8) -> str:
    if bit_depth == 16:
        return "fp32"
    return "fp16" if device in {"mps", "cuda"} else "fp32"


def _copy_artifact(src: Path, dst: Path | None) -> None:
    if dst is None:
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def _run_photo_scenario(
    spec: ScenarioSpec,
    *,
    weights: dict[str, Any],
    media: dict[str, Any],
    device: str,
    output_artifact: Path | None,
) -> dict[str, Any]:
    import torch

    import localsr.core.inference as inf_mod
    from localsr.core.image_io import ImageManager
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter

    assert spec.model_alias is not None and spec.media_key is not None
    w_info = weights[spec.model_alias]
    m_info = media[spec.media_key]
    ckpt = Path(w_info["path"])
    photo_path = Path(m_info["path"])
    precision = _precision_for_device(device, spec.bit_depth)

    adapter = ModelAdapter()
    info = adapter.inspect(str(ckpt))
    engine = InferenceEngine(adapter)
    manager = ImageManager()

    sub_stats = {"model_load_ms": 0.0, "safe_gc_ms": 0.0, "safe_empty_cache_ms": 0.0}
    orig_load_model = engine.load_model
    orig_clear = inf_mod._clear_device_cache
    orig_gc = inf_mod.gc.collect

    def timed_load_model(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_load_model(*args, **kwargs)
        sub_stats["model_load_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    def timed_clear(dev: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_clear(dev)
        sub_stats["safe_empty_cache_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    def timed_gc(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_gc(*args, **kwargs)
        sub_stats["safe_gc_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    engine.load_model = timed_load_model  # type: ignore[method-assign]
    inf_mod._clear_device_cache = timed_clear
    inf_mod.gc.collect = timed_gc

    tile_times_ms: list[float] = []
    last_tile_t = [0.0]

    def on_progress(_done: int, _total: int, _size: int) -> None:
        now = time.perf_counter()
        tile_times_ms.append((now - last_tile_t[0]) * 1000.0)
        last_tile_t[0] = now

    try:
        with tempfile.TemporaryDirectory(prefix="lsr-b0-photo-") as tmp:
            tmp_dir = Path(tmp)
            ext = "tiff" if spec.output_format == "tiff" else "png"
            out_path = tmp_dir / f"out.{ext}"

            t_load0 = time.perf_counter()
            loaded = manager.load(str(photo_path), bit_depth=spec.bit_depth)
            load_ms = (time.perf_counter() - t_load0) * 1000.0

            last_tile_t[0] = time.perf_counter()
            t_proc0 = time.perf_counter()
            writer = engine.process_image(
                loaded,
                info,
                str(ckpt),
                device,
                precision,
                tile_size=512,
                halo=16,
                cancel_event=threading.Event(),
                progress_callback=on_progress,
                safe_memory=spec.safe_memory,
                temporary_directory=str(tmp_dir),
                output_bit_depth=spec.bit_depth,
            )
            if device == "mps":
                torch.mps.synchronize()
            elif device == "cuda":
                torch.cuda.synchronize()
            proc_ms = (time.perf_counter() - t_proc0) * 1000.0

            t_save0 = time.perf_counter()
            manager.save(
                writer,
                str(out_path),
                spec.output_format,
                scale=info.scale,
                output_scale=spec.scale,
                temporary_directory=str(tmp_dir),
                output_bit_depth=spec.bit_depth,
            )
            save_ms = (time.perf_counter() - t_save0) * 1000.0
            writer.cleanup()

            out_bytes = out_path.stat().st_size
            if spec.output_format == "tiff":
                import tifffile

                arr = tifffile.imread(str(out_path))
                if arr.dtype.name != "uint16":
                    raise RuntimeError(f"Expected uint16 TIFF output, got {arr.dtype}")

            _copy_artifact(out_path, output_artifact)
    finally:
        inf_mod._clear_device_cache = orig_clear
        inf_mod.gc.collect = orig_gc

    model_load_ms = sub_stats["model_load_ms"]
    infer_ms = max(0.0, proc_ms - model_load_ms)
    total_ms = load_ms + proc_ms + save_ms
    return {
        "scenario": spec.name,
        "artifact_kind": "image",
        "device": device,
        "precision": precision,
        "safe_memory": spec.safe_memory,
        "input_fingerprint": {
            "media_sha256": m_info["sha256"],
            "model_sha256": w_info["sha256"],
            "model_id": w_info["model_id"],
            "scale": spec.scale,
            "bit_depth": spec.bit_depth,
            "output_format": spec.output_format,
            "safe_memory": spec.safe_memory,
            "coreml_disabled": os.environ.get("LOCALSR_DISABLE_COREML") == "1",
        },
        "total_ms": round(total_ms, 3),
        "stages_ms": {
            "load_ms": round(load_ms, 3),
            "model_load_ms": round(model_load_ms, 3),
            "infer_ms": round(infer_ms, 3),
            "save_ms": round(save_ms, 3),
        },
        "sub_timings_ms": {
            "safe_gc_ms": round(sub_stats["safe_gc_ms"], 3),
            "safe_empty_cache_ms": round(sub_stats["safe_empty_cache_ms"], 3),
            "tile_median_ms": round(sorted(tile_times_ms)[len(tile_times_ms) // 2], 3)
            if tile_times_ms
            else 0.0,
        },
        "tile_count": len(tile_times_ms),
        "output_bytes": out_bytes,
        "peak_rss_mb": common.peak_rss_mb(),
    }


def _ensure_large_384mp_png(cache_dir: Path) -> dict[str, Any]:
    from PIL import Image

    large_path = cache_dir / "media" / "large_384mp.png"
    if large_path.is_file():
        return {
            "path": str(large_path),
            "sha256": common.sha256_file(large_path),
            "size_bytes": large_path.stat().st_size,
        }

    src_24mp = cache_dir / "media" / "photo_24mp.png"
    if not src_24mp.is_file():
        raise FileNotFoundError(f"Missing {src_24mp}; run fetch first")
    Image.MAX_IMAGE_PIXELS = None
    with Image.open(src_24mp) as src:
        enlarged = src.resize((24000, 16000), Image.Resampling.BILINEAR)
        fd, tmp_name = tempfile.mkstemp(
            prefix=".large_384mp.", suffix=".png", dir=str(large_path.parent)
        )
        os.close(fd)
        tmp_path = Path(tmp_name)
        try:
            enlarged.save(tmp_path, format="PNG", compress_level=1)
            tmp_path.replace(large_path)
        finally:
            tmp_path.unlink(missing_ok=True)
    return {
        "path": str(large_path),
        "sha256": common.sha256_file(large_path),
        "size_bytes": large_path.stat().st_size,
    }


def _run_completion_preview_scenario(
    spec: ScenarioSpec,
    *,
    cache_dir: Path,
    device: str,
    output_artifact: Path | None,
) -> dict[str, Any]:
    from localsr.worker.result_preview import render_result_preview

    large_info = _ensure_large_384mp_png(cache_dir)
    t0 = time.perf_counter()
    msg = render_result_preview({"image_path": large_info["path"], "max_dimension": 2048})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    payload = json.loads(msg.to_json())
    data = payload.get("data") or {}
    if payload.get("type") != "preview_ready":
        raise RuntimeError(f"render_result_preview failed: {payload}")

    b64 = data.get("jpeg_base64") or data.get("png_base64") or ""
    if output_artifact is not None and b64:
        output_artifact.parent.mkdir(parents=True, exist_ok=True)
        output_artifact.write_bytes(base64.b64decode(b64))

    child_maxrss = _child_peak_rss()
    divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    child_rss_mb = round(child_maxrss / divisor, 2)
    self_rss_mb = common.peak_rss_mb()
    return {
        "scenario": spec.name,
        "artifact_kind": "image",
        "device": device,
        "input_fingerprint": {
            "large_png_sha256": large_info["sha256"],
            "max_dimension": 2048,
        },
        "total_ms": round(elapsed_ms, 3),
        "stages_ms": {"preview_render_ms": round(elapsed_ms, 3)},
        "preview_width": data.get("preview_width"),
        "preview_height": data.get("preview_height"),
        "self_peak_rss_mb": self_rss_mb,
        "child_peak_rss_mb": child_rss_mb,
        "peak_rss_mb": max(self_rss_mb, child_rss_mb),
    }


def _run_video_scenario(
    spec: ScenarioSpec,
    *,
    weights: dict[str, Any],
    media: dict[str, Any],
    device: str,
    max_frames: int | None,
    output_artifact: Path | None,
) -> dict[str, Any]:
    import localsr.core.inference as inf_mod
    import localsr.core.video_pipeline as vp_mod
    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.video_pipeline import VideoJobConfig, run_video_job

    assert spec.model_alias is not None and spec.media_key is not None
    w_info = weights[spec.model_alias]
    m_info = media[spec.media_key]
    ckpt = Path(w_info["path"])
    src_video = Path(m_info["path"])
    precision = _precision_for_device(device)

    adapter = ModelAdapter()
    info = adapter.inspect(str(ckpt))
    engine = InferenceEngine(adapter)

    stats = {
        "model_load_ms": 0.0,
        "decode_ms": 0.0,
        "infer_ms": 0.0,
        "encode_call_ms": 0.0,
        "safe_gc_ms": 0.0,
        "safe_empty_cache_ms": 0.0,
    }
    orig_load_model = engine.load_model
    orig_process_frame = engine.process_frame
    orig_decode = vp_mod.decode_timed_frames
    orig_encode = vp_mod.encode_video
    orig_clear = inf_mod._clear_device_cache
    orig_gc = inf_mod.gc.collect

    def timed_load_model(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_load_model(*args, **kwargs)
        stats["model_load_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    def timed_process_frame(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_process_frame(*args, **kwargs)
        stats["infer_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    def timed_decode(*args: Any, **kwargs: Any) -> Any:
        gen = orig_decode(*args, **kwargs)
        it = iter(gen)
        while True:
            t0 = time.perf_counter()
            try:
                item = next(it)
            except StopIteration:
                stats["decode_ms"] += (time.perf_counter() - t0) * 1000.0
                return
            stats["decode_ms"] += (time.perf_counter() - t0) * 1000.0
            yield item

    def timed_encode(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_encode(*args, **kwargs)
        stats["encode_call_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    def timed_clear(dev: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_clear(dev)
        stats["safe_empty_cache_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    def timed_gc(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        res = orig_gc(*args, **kwargs)
        stats["safe_gc_ms"] += (time.perf_counter() - t0) * 1000.0
        return res

    engine.load_model = timed_load_model  # type: ignore[method-assign]
    engine.process_frame = timed_process_frame  # type: ignore[method-assign]
    vp_mod.decode_timed_frames = timed_decode
    vp_mod.encode_video = timed_encode
    inf_mod._clear_device_cache = timed_clear
    inf_mod.gc.collect = timed_gc

    frame_count = [0]
    frame_times_ms: list[float] = []
    last_frame_t = [0.0]

    def on_frame_completed(_idx: int, _total: int, _b64: str) -> None:
        now = time.perf_counter()
        frame_times_ms.append((now - last_frame_t[0]) * 1000.0)
        last_frame_t[0] = now
        frame_count[0] += 1

    try:
        with tempfile.TemporaryDirectory(prefix="lsr-b0-video-") as tmp:
            tmp_dir = Path(tmp)
            out_video = tmp_dir / "out_x2.mkv"
            cfg = VideoJobConfig(
                video_path=str(src_video),
                model_path=str(ckpt),
                output_video_path=str(out_video),
                model_info=info,
                device_str=device,
                precision_str=precision,
                tile_size=512,
                halo=16,
                safe_memory=spec.safe_memory,
                container="mkv",
                video_codec="ffv1",
                output_scale=spec.scale,
                end_frame=(max_frames - 1) if max_frames is not None else None,
                temporary_directory=str(tmp_dir),
            )
            last_frame_t[0] = time.perf_counter()
            t0 = time.perf_counter()
            result = run_video_job(
                cfg,
                engine,
                threading.Event(),
                frame_completed_cb=on_frame_completed,
            )
            total_ms = (time.perf_counter() - t0) * 1000.0
            _copy_artifact(out_video, output_artifact)
    finally:
        vp_mod.decode_timed_frames = orig_decode
        vp_mod.encode_video = orig_encode
        inf_mod._clear_device_cache = orig_clear
        inf_mod.gc.collect = orig_gc

    # encode_video consumes the lazy generator, so pure encode/resize/mux time excludes decode + infer.
    encode_only_ms = max(0.0, stats["encode_call_ms"] - stats["decode_ms"] - stats["infer_ms"])
    setup_ms = max(0.0, total_ms - stats["model_load_ms"] - stats["encode_call_ms"])
    frames = result.frames_processed or frame_count[0]
    fps = frames / max(total_ms / 1000.0, 1e-6)
    infer_fps = frames / max(stats["infer_ms"] / 1000.0, 1e-6)
    return {
        "scenario": spec.name,
        "artifact_kind": "video",
        "device": device,
        "precision": precision,
        "safe_memory": spec.safe_memory,
        "input_fingerprint": {
            "media_sha256": m_info["sha256"],
            "model_sha256": w_info["sha256"],
            "model_id": w_info["model_id"],
            "output_scale": spec.scale,
            "safe_memory": spec.safe_memory,
            "max_frames": max_frames,
            "coreml_disabled": os.environ.get("LOCALSR_DISABLE_COREML") == "1",
        },
        "frames": frames,
        "fps": round(fps, 4),
        "infer_fps": round(infer_fps, 4),
        "total_ms": round(total_ms, 3),
        "stages_ms": {
            "setup_ms": round(setup_ms, 3),
            "model_load_ms": round(stats["model_load_ms"], 3),
            "decode_ms": round(stats["decode_ms"], 3),
            "infer_ms": round(stats["infer_ms"], 3),
            "encode_ms": round(encode_only_ms, 3),
        },
        "sub_timings_ms": {
            "safe_gc_ms": round(stats["safe_gc_ms"], 3),
            "safe_empty_cache_ms": round(stats["safe_empty_cache_ms"], 3),
            "frame_median_ms": round(sorted(frame_times_ms)[len(frame_times_ms) // 2], 3)
            if frame_times_ms
            else 0.0,
        },
        "peak_rss_mb": common.peak_rss_mb(),
    }


def _measure_worker_handshake(cmd: list[str], *, cwd: Path, env: dict[str, str]) -> dict[str, Any]:
    t0 = time.perf_counter()
    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd),
        env=env,
        text=True,
        encoding="utf-8",
    )
    assert proc.stdin is not None and proc.stdout is not None
    ready_ms = 0.0
    engine_info_ms = 0.0
    capabilities_ms = 0.0
    feature_count = 0
    device_count = 0
    try:
        while True:
            line = proc.stdout.readline()
            if not line:
                err = proc.stderr.read() if proc.stderr is not None else ""
                raise RuntimeError(f"worker exited early (rc={proc.poll()}): {err}")
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                continue
            kind = msg.get("type")
            if kind == "worker_ready":
                ready_ms = (time.perf_counter() - t0) * 1000.0
                proc.stdin.write(
                    json.dumps(
                        {
                            "type": "handshake_request",
                            "data": {
                                "client_name": "LocalSR",
                                "client_version": "0.8.0",
                                "protocol_version": 1,
                            },
                        }
                    )
                    + "\n"
                )
                proc.stdin.flush()
            elif kind == "engine_info":
                engine_info_ms = (time.perf_counter() - t0) * 1000.0
                feature_count = len(msg.get("data", {}).get("features", []))
                proc.stdin.write(json.dumps({"type": "capabilities_request", "data": {}}) + "\n")
                proc.stdin.flush()
            elif kind == "capabilities_info":
                capabilities_ms = (time.perf_counter() - t0) * 1000.0
                device_count = len(msg.get("data", {}).get("devices", []))
                proc.stdin.write(json.dumps({"type": "shutdown_request", "data": {}}) + "\n")
                proc.stdin.flush()
                break
        proc.wait(timeout=15)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
    child_maxrss = _child_peak_rss()
    divisor = (1024.0 * 1024.0) if sys.platform == "darwin" else 1024.0
    return {
        "worker_ready_ms": round(ready_ms, 3),
        "engine_info_ms": round(engine_info_ms, 3),
        "handshake_delta_ms": round(engine_info_ms - ready_ms, 3),
        "capabilities_info_ms": round(capabilities_ms, 3),
        "capabilities_delta_ms": round(capabilities_ms - engine_info_ms, 3),
        "feature_count": feature_count,
        "device_count": device_count,
        "peak_rss_mb": round(child_maxrss / divisor, 2),
    }


def _run_startup_source(target_root: Path, device: str) -> dict[str, Any]:
    src_dir = target_root / "src"
    env = dict(os.environ, PYTHONPATH=str(src_dir), PYTHONUTF8="1")
    measured = _measure_worker_handshake(
        [sys.executable, "-u", "-m", "localsr.worker"],
        cwd=target_root,
        env=env,
    )
    return {
        "scenario": "startup_source",
        "artifact_kind": "none",
        "device": device,
        "input_fingerprint": {"mode": "source", "python": sys.version.split()[0]},
        "total_ms": measured["capabilities_info_ms"],
        "stages_ms": {
            "worker_ready_ms": measured["worker_ready_ms"],
            "handshake_delta_ms": measured["handshake_delta_ms"],
            "capabilities_delta_ms": measured["capabilities_delta_ms"],
        },
        "feature_count": measured["feature_count"],
        "device_count": measured["device_count"],
        "peak_rss_mb": measured["peak_rss_mb"],
    }


def _run_startup_frozen(engine_exe: Path | None, device: str) -> dict[str, Any]:
    if engine_exe is None:
        raise ValueError("startup_frozen requires --engine <path-to-localsr-worker>")
    if not engine_exe.is_file():
        raise FileNotFoundError(f"Frozen engine executable not found: {engine_exe}")
    env = dict(os.environ, PYTHONUTF8="1")
    measured = _measure_worker_handshake([str(engine_exe)], cwd=engine_exe.parent, env=env)
    return {
        "scenario": "startup_frozen",
        "artifact_kind": "none",
        "device": device,
        "input_fingerprint": {"mode": "frozen", "engine": str(engine_exe.name)},
        "total_ms": measured["capabilities_info_ms"],
        "stages_ms": {
            "worker_ready_ms": measured["worker_ready_ms"],
            "handshake_delta_ms": measured["handshake_delta_ms"],
            "capabilities_delta_ms": measured["capabilities_delta_ms"],
        },
        "feature_count": measured["feature_count"],
        "device_count": measured["device_count"],
        "peak_rss_mb": measured["peak_rss_mb"],
    }


def _run_memory_snapshot(device: str, iterations: int = 20) -> dict[str, Any]:
    from localsr.core.hardware import get_memory_snapshot

    samples: list[float] = []
    last_snap: dict[str, Any] = {}
    for _ in range(iterations):
        t0 = time.perf_counter()
        last_snap = get_memory_snapshot(device)
        samples.append((time.perf_counter() - t0) * 1000.0)
    stats = common.summarize_series(samples)
    return {
        "scenario": "memory_snapshot",
        "artifact_kind": "none",
        "device": device,
        "input_fingerprint": {"device": device, "iterations": iterations},
        "total_ms": stats["median"],
        "stages_ms": {
            "snapshot_median_ms": stats["median"],
            "snapshot_p10_ms": stats["p10"],
            "snapshot_p90_ms": stats["p90"],
        },
        "samples_ms": [round(x, 3) for x in samples],
        "snapshot_keys": sorted(last_snap.keys()),
        "peak_rss_mb": common.peak_rss_mb(),
    }


def _run_host_calls(target_root: Path, device: str) -> dict[str, Any]:
    tauri_dir = target_root / "desktop" / "src-tauri"
    if not tauri_dir.is_dir():
        raise FileNotFoundError(f"Missing desktop/src-tauri under {target_root}")
    env = dict(os.environ)
    rustup_bin = Path("/opt/homebrew/opt/rustup/bin")
    if rustup_bin.is_dir():
        env["PATH"] = f"{rustup_bin}:{env.get('PATH', '')}"
    t0 = time.perf_counter()
    proc = subprocess.run(
        [
            "cargo",
            "test",
            "--release",
            "--lib",
            "perf_bench::host_baseline_timings",
            "--",
            "--ignored",
            "--nocapture",
        ],
        cwd=str(tauri_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=600,
    )
    wall_ms = (time.perf_counter() - t0) * 1000.0
    if proc.returncode != 0:
        raise RuntimeError(
            f"Rust host perf_bench failed (rc={proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )
    host_metrics: dict[str, Any] | None = None
    for line in proc.stdout.splitlines():
        if line.startswith("PERF_JSON:"):
            host_metrics = json.loads(line.removeprefix("PERF_JSON:"))
            break
    if host_metrics is None:
        raise RuntimeError(f"Missing PERF_JSON in cargo output:\n{proc.stdout}")
    stages = {
        k: float(v)
        for k, v in host_metrics.items()
        if isinstance(v, (int, float)) and k.endswith("_ms_median")
    }
    return {
        "scenario": "host_calls",
        "artifact_kind": "none",
        "device": device,
        "input_fingerprint": {"target": "cargo-release-perf_bench"},
        "total_ms": round(float(host_metrics.get("snapshot_pop_total_ms_median", 0.0)), 3),
        "cargo_wall_ms": round(wall_ms, 2),
        "stages_ms": stages,
        "host_metrics": host_metrics,
        "peak_rss_mb": common.peak_rss_mb(),
    }


def run_scenario(
    name: str,
    *,
    cache_dir: Path,
    target_root: Path,
    device_arg: str,
    engine_exe: Path | None,
    max_frames: int | None,
    no_coreml: bool,
    output_artifact: Path | None,
) -> dict[str, Any]:
    if name not in SCENARIOS:
        known = ", ".join(sorted(SCENARIOS))
        raise KeyError(f"Unknown scenario {name!r}. Known scenarios: {known}")
    spec = SCENARIOS[name]

    os.environ["LOCALSR_COREML_CACHE"] = str(cache_dir / "coreml")
    if no_coreml:
        os.environ["LOCALSR_DISABLE_COREML"] = "1"

    # Put target_root/src first on sys.path before importing localsr.*.
    target_src = str((target_root / "src").resolve())
    if target_src in sys.path:
        sys.path.remove(target_src)
    sys.path.insert(0, target_src)

    if spec.kind == "startup_source":
        return _run_startup_source(target_root, device_arg)
    if spec.kind == "startup_frozen":
        return _run_startup_frozen(engine_exe, device_arg)
    if spec.kind == "host_calls":
        return _run_host_calls(target_root, device_arg)

    device = _resolve_device(device_arg)
    if spec.kind == "memory_snapshot":
        return _run_memory_snapshot(device)

    catalog_path = common.ROOT / common.CATALOG_REL_PATH
    weights_manifest = common.ensure_weights(cache_dir, catalog_path, download=False)
    media_manifest = common.ensure_media(cache_dir)

    if spec.kind == "preview":
        return _run_completion_preview_scenario(
            spec,
            cache_dir=cache_dir,
            device=device,
            output_artifact=output_artifact,
        )
    if spec.kind == "photo":
        return _run_photo_scenario(
            spec,
            weights=weights_manifest["weights"],
            media=media_manifest,
            device=device,
            output_artifact=output_artifact,
        )
    if spec.kind == "video":
        return _run_video_scenario(
            spec,
            weights=weights_manifest["weights"],
            media=media_manifest,
            device=device,
            max_frames=max_frames,
            output_artifact=output_artifact,
        )
    raise RuntimeError(f"Unsupported scenario kind: {spec.kind}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    p_fetch = sub.add_parser("fetch", help="Download real catalog weights and build media inputs.")
    p_fetch.add_argument("--cache", type=Path, default=common.default_cache_dir())

    sub.add_parser("list", help="List available scenario names and descriptions.")

    p_run = sub.add_parser("run", help="Run one named scenario.")
    p_run.add_argument("--scenario", required=True)
    p_run.add_argument("--cache", type=Path, default=common.default_cache_dir())
    p_run.add_argument("--target-root", type=Path, default=common.ROOT)
    p_run.add_argument("--device", default="auto", choices=["auto", "mps", "cuda", "cpu"])
    p_run.add_argument("--engine", type=Path, default=None)
    p_run.add_argument("--max-frames", type=int, default=None)
    p_run.add_argument("--no-coreml", action="store_true")
    p_run.add_argument("--output-artifact", type=Path, default=None)
    p_run.add_argument("--out", type=Path, default=None)

    args = parser.parse_args()
    if args.command == "list":
        for name in sorted(SCENARIOS):
            print(f"{name:34s} {SCENARIOS[name].description}")
        return 0

    if args.command == "fetch":
        cache_dir = common.validate_cache_dir(args.cache)
        weights = common.ensure_weights(cache_dir, common.ROOT / common.CATALOG_REL_PATH)
        media = common.ensure_media(cache_dir)
        payload = {"cache_dir": str(cache_dir), "weights": weights, "media": media}
        print(json.dumps(payload, indent=2))
        return 0

    if args.command == "run":
        cache_dir = common.validate_cache_dir(args.cache)
        res = run_scenario(
            args.scenario,
            cache_dir=cache_dir,
            target_root=args.target_root.resolve(),
            device_arg=args.device,
            engine_exe=args.engine.resolve() if args.engine else None,
            max_frames=args.max_frames,
            no_coreml=args.no_coreml,
            output_artifact=args.output_artifact,
        )
        if args.out is not None:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(json.dumps(res, indent=2), encoding="utf-8")
        print("RESULT_JSON:" + json.dumps(res))
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
