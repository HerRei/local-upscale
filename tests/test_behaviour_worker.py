"""Unit and integration tests for packaging/behaviour_worker.py (T2: M17 + M15)."""

from __future__ import annotations

import importlib.util
import os
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import av
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_behaviour_worker():
    path = ROOT / "packaging" / "behaviour_worker.py"
    spec = importlib.util.spec_from_file_location("localsr_behaviour_worker", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bw = _load_behaviour_worker()


def _write_flat_png(path: Path, width: int, height: int, *, bit_depth: int = 8) -> Path:
    bpp = 3 * (bit_depth // 8)
    raw_rows = b"".join(b"\x00" + (b"\x00" * (width * bpp)) for _ in range(height))
    ihdr = struct.pack(">IIBBBBB", width, height, bit_depth, 2, 0, 0, 0)
    payload = (
        bw.PNG_SIGNATURE
        + bw._png_chunk(b"IHDR", ihdr)
        + bw._png_chunk(b"IDAT", zlib.compress(raw_rows))
        + bw._png_chunk(b"IEND", b"")
    )
    path.write_bytes(payload)
    return path


def test_tiny_nerve_safetensors_loads_as_2x_without_pickle(tmp_path):
    from localsr.core.model_adapter import ModelAdapter

    model_path = bw.write_tiny_nerve_safetensors(tmp_path / "tiny_nerve.safetensors", scale=2)
    assert model_path.stat().st_size < 16_384
    info = ModelAdapter(allow_unverified_checkpoints=False).inspect(str(model_path))
    assert info.scale == 2
    assert info.architecture == "NERVE"


def test_m17_photo_verifier_accepts_valid_and_rejects_corrupt_outputs(tmp_path):
    good = bw.write_synthetic_png(tmp_path / "good.png", width=64, height=64)
    report = bw.verify_photo_output(
        good,
        expected_width=64,
        expected_height=64,
        expected_bit_depth=8,
        expected_channels=3,
    )
    assert (report["width"], report["height"], report["bit_depth"]) == (64, 64, 8)
    assert report["max_pixel"] - report["min_pixel"] >= 8

    # Wrong dimensions
    wrong_dim = bw.write_synthetic_png(tmp_path / "wrong_dim.png", width=32, height=32)
    with pytest.raises(AssertionError, match="M17: photo dimensions"):
        bw.verify_photo_output(wrong_dim, expected_width=64, expected_height=64)

    # Wrong bit depth (16-bit instead of 8-bit)
    wrong_depth = _write_flat_png(tmp_path / "depth16.png", 64, 64, bit_depth=16)
    with pytest.raises(AssertionError, match="M17: photo bit depth"):
        bw.verify_photo_output(wrong_depth, expected_width=64, expected_height=64)

    # Flat black output
    flat = _write_flat_png(tmp_path / "flat.png", 64, 64, bit_depth=8)
    with pytest.raises(AssertionError, match="M17: photo pixels appear flat"):
        bw.verify_photo_output(flat, expected_width=64, expected_height=64)

    # Corrupt/truncated PNG
    corrupt = tmp_path / "corrupt.png"
    corrupt.write_bytes(good.read_bytes()[:40])
    with pytest.raises(AssertionError, match="M17:"):
        bw.verify_photo_output(corrupt, expected_width=64, expected_height=64)


def test_m17_video_verifier_accepts_valid_and_rejects_bad_outputs(tmp_path):
    good = bw.write_synthetic_video(
        tmp_path / "good.mkv", width=64, height=64, frame_count=6, fps=12
    )
    report = bw.verify_video_output(
        good,
        expected_width=64,
        expected_height=64,
        expected_frames=6,
        expected_bit_depth=8,
        expect_audio=True,
    )
    assert (report["width"], report["height"], report["frames"]) == (64, 64, 6)
    assert report["video_streams"] == 1
    assert report["audio_streams"] == 1

    # Wrong frame count
    with pytest.raises(AssertionError, match="M17: video frame count"):
        bw.verify_video_output(
            good,
            expected_width=64,
            expected_height=64,
            expected_frames=10,
            expected_bit_depth=8,
            expect_audio=True,
        )

    # Wrong dimensions
    with pytest.raises(AssertionError, match="M17: video dimensions"):
        bw.verify_video_output(
            good,
            expected_width=128,
            expected_height=128,
            expected_frames=6,
            expected_bit_depth=8,
            expect_audio=True,
        )

    # Missing audio stream when audio is expected
    no_audio = tmp_path / "no_audio.mkv"
    with av.open(str(no_audio), "w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=12)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        rgb = np.tile(np.linspace(10, 240, 64, dtype=np.uint8)[None, :, None], (64, 1, 3))
        for i in range(6):
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = i
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)
    with pytest.raises(AssertionError, match="M17: video output lost its audio stream"):
        bw.verify_video_output(
            no_audio,
            expected_width=64,
            expected_height=64,
            expected_frames=6,
            expected_bit_depth=8,
            expect_audio=True,
        )


def test_m15_child_process_census_detects_stray_child_and_passes_when_clean():
    # Spawn a tiny parent process that spawns a lingering grandchild, then verify M15 flags it.
    parent_code = (
        "import subprocess, sys, time; "
        "c = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)'], "
        "stdin=subprocess.DEVNULL); "
        "print(c.pid, flush=True); "
        "time.sleep(30)"
    )
    parent = subprocess.Popen(
        [sys.executable, "-c", parent_code],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    )
    grandchild_pid: int | None = None
    try:
        assert parent.stdout is not None
        line = parent.stdout.readline().strip()
        grandchild_pid = int(line)
        with pytest.raises(AssertionError, match="M15: stray child processes alive"):
            bw.assert_no_stray_children(parent.pid, phase="synthetic_leak", settle_seconds=0.05)
    finally:
        if grandchild_pid is not None:
            try:
                os.kill(grandchild_pid, 9)
            except OSError:
                pass
        parent.kill()
        parent.wait(timeout=5)
        if parent.stdout is not None:
            parent.stdout.close()

    # Once both are terminated, the census passes with zero stray children.
    bw.assert_no_stray_children(
        parent.pid,
        phase="after_cleanup",
        settle_seconds=0.5,
        extra_pids=[grandchild_pid] if grandchild_pid is not None else None,
    )


def _worker_interpreter(env: dict[str, str]) -> str:
    """The interpreter that is the worker process itself. In a Windows virtual environment
    sys.executable is a launcher that runs the base interpreter as its child, which the M15
    census rightly counts as a stray child; start the base interpreter as the launcher does."""
    base = getattr(sys, "_base_executable", sys.executable)
    if sys.platform == "win32" and sys.prefix != sys.base_prefix and base != sys.executable:
        env["__PYVENV_LAUNCHER__"] = sys.executable
        return base
    return sys.executable


def test_behaviour_worker_runs_real_cpu_photo_and_video_jobs_end_to_end():
    env = dict(os.environ, PYTHONPATH=str((ROOT / "src").resolve()))
    report = bw.run_behaviour_check(
        [_worker_interpreter(env), "-m", "localsr.worker.server"],
        env=env,
        run_import_check=False,
        timeout=120.0,
    )
    assert report["passed"] is True
    assert report["photo"]["width"] == 64
    assert report["photo"]["height"] == 64
    assert report["photo"]["bit_depth"] == 8
    assert report["video"]["width"] == 64
    assert report["video"]["height"] == 64
    assert report["video"]["frames"] == 6
    assert report["video"]["audio_streams"] == 1
    assert report["stray_children"] == 0
