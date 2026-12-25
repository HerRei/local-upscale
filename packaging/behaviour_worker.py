"""Behaviour check for a packaged (or source) LocalSR worker without a GUI.

Upgrades the handshake-only smoke check (T2) by running:
1. Handshake, capability IPC, Core ML check on MPS, and (for frozen binaries)
   ``--import-check``.
2. One real tiny photo job (32x32 synthetic PNG, 2x CPU inference via a tiny
   inline NERVE safetensors model) through the worker JSONL protocol, verified
   against M17 output integrity.
3. One short synthetic video job (32x32, 6 frames + mono audio, 2x CPU
   inference) through the JSONL protocol, verified against M17 output
   integrity (dimensions, bit depth, streams, monotonic PTS, valid decode).
   With ``--system-video-helper`` (macOS) a second one is written as H.264 MP4, which
   only the system codec helper ``localsr-media`` encodes, and checked with that helper.
4. M15 child-process census after each job and after shutdown (zero stray
   descendant processes left alive).
"""

from __future__ import annotations

import argparse
import json
import math
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import zlib
from fractions import Fraction
from pathlib import Path
from typing import Any

PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_COLOUR_CHANNELS = {0: 1, 2: 3, 4: 2, 6: 4}


def write_tiny_nerve_safetensors(path: Path, *, scale: int = 2, dim: int = 4) -> Path:
    """Write a ~4 KB zero-weight NERVE safetensors checkpoint using only stdlib.

    NERVE's forward pass is ``out + bicubic(x)``, so zero weights execute the
    real PyTorch/Spandrel/NERVE model path and produce a deterministic, valid
    ``scale``x bicubic result with no external downloads or pickle loading.
    """
    tensors: list[tuple[str, tuple[int, ...]]] = [
        ("stem.weight", (dim, 3, 5, 5)),
        ("blocks.0.conv1.weight", (dim, dim, 3, 3)),
        ("blocks.0.conv2.weight", (dim, dim, 3, 3)),
        ("upsampler.0.weight", (3 * scale * scale, dim, 3, 3)),
    ]
    header: dict[str, Any] = {}
    offset = 0
    for name, shape in tensors:
        count = 1
        for axis in shape:
            count *= axis
        nbytes = count * 4  # F32
        header[name] = {
            "dtype": "F32",
            "shape": list(shape),
            "data_offsets": [offset, offset + nbytes],
        }
        offset += nbytes
    header_bytes = json.dumps(header, separators=(",", ":")).encode("utf-8")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("wb") as handle:
        handle.write(struct.pack("<Q", len(header_bytes)))
        handle.write(header_bytes)
        handle.write(b"\x00" * offset)
    return path


def _png_chunk(chunk_type: bytes, data: bytes) -> bytes:
    crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + chunk_type + data + struct.pack(">I", crc)


def write_synthetic_png(path: Path, *, width: int = 32, height: int = 32) -> Path:
    """Write a non-flat 8-bit RGB synthetic PNG using only Python stdlib."""
    rows = bytearray()
    for y in range(height):
        rows.append(0)  # Filter type 0 (None)
        gy = int((y * 220) / max(1, height - 1)) + 16
        for x in range(width):
            rx = int((x * 220) / max(1, width - 1)) + 16
            bx = int((((x + y) % max(1, width)) * 200) / max(1, width - 1)) + 24
            rows.extend((rx, gy, bx))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    payload = (
        PNG_SIGNATURE
        + _png_chunk(b"IHDR", ihdr)
        + _png_chunk(b"IDAT", zlib.compress(bytes(rows), level=6))
        + _png_chunk(b"IEND", b"")
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def write_synthetic_video(
    path: Path,
    *,
    width: int = 32,
    height: int = 32,
    frame_count: int = 6,
    fps: int = 12,
) -> Path:
    """Create a tiny synthetic video with mono audio using PyAV (or ffmpeg fallback)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        import av
        import numpy as np
    except ImportError:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RuntimeError(
                "Need PyAV or ffmpeg on PATH to create the synthetic video fixture."
            ) from None
        duration = f"{frame_count / fps:.4f}"
        subprocess.run(
            [
                ffmpeg,
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc2=size={width}x{height}:rate={fps}:duration={duration}",
                "-f",
                "lavfi",
                "-i",
                f"sine=frequency=440:sample_rate=48000:duration={duration}",
                "-c:v",
                "ffv1",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "pcm_s16le",
                "-frames:v",
                str(frame_count),
                str(path),
            ],
            stdin=subprocess.DEVNULL,
            check=True,
            capture_output=True,
            timeout=30,
        )
        return path

    sample_rate = 48000
    with av.open(str(path), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=fps)
        video.width = width
        video.height = height
        video.pix_fmt = "yuv420p"
        audio = container.add_stream("pcm_s16le", rate=sample_rate, layout="mono")

        xs = np.linspace(20, 235, width, dtype=np.uint8)
        ys = np.linspace(20, 235, height, dtype=np.uint8)
        for index in range(frame_count):
            rgb = np.zeros((height, width, 3), dtype=np.uint8)
            rgb[:, :, 0] = np.clip(xs[None, :].astype(np.int32) + index * 12, 0, 255).astype(
                np.uint8
            )
            rgb[:, :, 1] = ys[:, None]
            rgb[:, :, 2] = (40 + index * 30) % 256
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = index
            frame.time_base = Fraction(1, fps)
            for packet in video.encode(frame):
                container.mux(packet)
        for packet in video.encode(None):
            container.mux(packet)

        total_samples = round((frame_count / fps) * sample_rate)
        written = 0
        chunk_size = 1024
        while written < total_samples:
            count = min(chunk_size, total_samples - written)
            idx = np.arange(written, written + count, dtype=np.float64)
            samples = np.rint(np.sin(2.0 * math.pi * 440.0 * idx / sample_rate) * 10000).astype(
                "<i2"
            )
            aframe = av.AudioFrame.from_ndarray(samples[None, :], format="s16", layout="mono")
            aframe.sample_rate = sample_rate
            aframe.pts = written
            aframe.time_base = Fraction(1, sample_rate)
            for packet in audio.encode(aframe):
                container.mux(packet)
            written += count
        for packet in audio.encode(None):
            container.mux(packet)
    return path


def _paeth_predictor(a: int, b: int, c: int) -> int:
    p = a + b - c
    pa = abs(p - a)
    pb = abs(p - b)
    pc = abs(p - c)
    if pa <= pb and pa <= pc:
        return a
    if pb <= pc:
        return b
    return c


def _decode_png_stdlib(raw: bytes) -> tuple[int, int, int, int, bytes]:
    """Decode an 8/16-bit non-interlaced PNG using only stdlib for zero-dep M17 checks."""
    if not raw.startswith(PNG_SIGNATURE):
        raise AssertionError("M17: photo output does not start with a valid PNG signature.")
    pos = len(PNG_SIGNATURE)
    width = height = bit_depth = colour_type = interlace = -1
    idat = bytearray()
    saw_iend = False
    while pos + 8 <= len(raw):
        length, chunk_type = struct.unpack(">I4s", raw[pos : pos + 8])
        pos += 8
        if pos + length + 4 > len(raw):
            raise AssertionError("M17: truncated PNG chunk in photo output.")
        data = raw[pos : pos + length]
        expected_crc = struct.unpack(">I", raw[pos + length : pos + length + 4])[0]
        actual_crc = zlib.crc32(chunk_type + data) & 0xFFFFFFFF
        if expected_crc != actual_crc:
            raise AssertionError(f"M17: corrupt PNG CRC in chunk {chunk_type!r}.")
        pos += length + 4
        if chunk_type == b"IHDR":
            width, height, bit_depth, colour_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", data
            )
        elif chunk_type == b"IDAT":
            idat.extend(data)
        elif chunk_type == b"IEND":
            saw_iend = True
            break
    if width <= 0 or height <= 0 or not saw_iend:
        raise AssertionError("M17: PNG missing valid IHDR or IEND.")
    if colour_type not in _PNG_COLOUR_CHANNELS:
        raise AssertionError(f"M17: unexpected PNG colour type {colour_type}.")
    if interlace != 0:
        raise AssertionError("M17: interlaced PNG not expected from worker output.")
    channels = _PNG_COLOUR_CHANNELS[colour_type]
    bpp = channels * (bit_depth // 8)
    stride = width * bpp
    decompressed = zlib.decompress(bytes(idat))
    if len(decompressed) != height * (1 + stride):
        raise AssertionError(
            f"M17: decoded PNG byte length {len(decompressed)} != expected {height * (1 + stride)}."
        )
    pixels = bytearray(height * stride)
    prev = bytes(stride)
    for y in range(height):
        row_start = y * (1 + stride)
        filt = decompressed[row_start]
        src = decompressed[row_start + 1 : row_start + 1 + stride]
        recon = bytearray(stride)
        if filt == 0:
            recon[:] = src
        elif filt == 1:
            for i in range(stride):
                left = recon[i - bpp] if i >= bpp else 0
                recon[i] = (src[i] + left) & 0xFF
        elif filt == 2:
            for i in range(stride):
                recon[i] = (src[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = recon[i - bpp] if i >= bpp else 0
                recon[i] = (src[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                left = recon[i - bpp] if i >= bpp else 0
                up = prev[i]
                up_left = prev[i - bpp] if i >= bpp else 0
                recon[i] = (src[i] + _paeth_predictor(left, up, up_left)) & 0xFF
        else:
            raise AssertionError(f"M17: invalid PNG filter byte {filt}.")
        pixels[y * stride : (y + 1) * stride] = recon
        prev = bytes(recon)
    return width, height, bit_depth, channels, bytes(pixels)


def verify_photo_output(
    path: Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_bit_depth: int = 8,
    expected_channels: int = 3,
) -> dict[str, Any]:
    """Assert M17 output integrity for a rendered PNG photo."""
    if not path.is_file():
        raise AssertionError(f"M17: photo output file missing: {path}")
    raw = path.read_bytes()
    if not raw:
        raise AssertionError(f"M17: photo output file is empty: {path}")
    width, height, bit_depth, channels, pixels = _decode_png_stdlib(raw)
    if (width, height) != (expected_width, expected_height):
        raise AssertionError(
            f"M17: photo dimensions {(width, height)} != expected {(expected_width, expected_height)}."
        )
    if bit_depth != expected_bit_depth:
        raise AssertionError(f"M17: photo bit depth {bit_depth} != expected {expected_bit_depth}.")
    if channels != expected_channels:
        raise AssertionError(f"M17: photo channels {channels} != expected {expected_channels}.")
    min_val = min(pixels)
    max_val = max(pixels)
    if max_val - min_val < 8:
        raise AssertionError(f"M17: photo pixels appear flat/corrupt (range {min_val}..{max_val}).")
    return {
        "width": width,
        "height": height,
        "bit_depth": bit_depth,
        "channels": channels,
        "min_pixel": min_val,
        "max_pixel": max_val,
        "size_bytes": len(raw),
    }


def _bit_depth_from_pix_fmt(pix_fmt: str) -> int:
    if "16" in pix_fmt or "48" in pix_fmt:
        return 16
    if "12" in pix_fmt:
        return 12
    if "10" in pix_fmt:
        return 10
    return 8


def verify_video_output(
    path: Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_frames: int,
    expected_bit_depth: int = 8,
    expect_audio: bool = True,
) -> dict[str, Any]:
    """Assert M17 output integrity for a rendered video file."""
    if not path.is_file():
        raise AssertionError(f"M17: video output file missing: {path}")
    size_bytes = path.stat().st_size
    if size_bytes == 0:
        raise AssertionError(f"M17: video output file is empty: {path}")

    try:
        import av
    except ImportError:
        return _verify_video_output_ffprobe(
            path,
            expected_width=expected_width,
            expected_height=expected_height,
            expected_frames=expected_frames,
            expected_bit_depth=expected_bit_depth,
            expect_audio=expect_audio,
            size_bytes=size_bytes,
        )

    with av.open(str(path)) as container:
        video_streams = list(container.streams.video)
        audio_streams = list(container.streams.audio)
        if not video_streams:
            raise AssertionError("M17: video output has no video stream.")
        if expect_audio and not audio_streams:
            raise AssertionError("M17: video output lost its audio stream.")
        pix_fmt = video_streams[0].pix_fmt or ""
        bit_depth = _bit_depth_from_pix_fmt(pix_fmt)
        if bit_depth != expected_bit_depth:
            raise AssertionError(
                f"M17: video bit depth {bit_depth} (pix_fmt={pix_fmt!r}) "
                f"!= expected {expected_bit_depth}."
            )
        frames = list(container.decode(video=0))
        if len(frames) != expected_frames:
            raise AssertionError(
                f"M17: video frame count {len(frames)} != expected {expected_frames}."
            )
        dims = (frames[0].width, frames[0].height)
        if dims != (expected_width, expected_height):
            raise AssertionError(
                f"M17: video dimensions {dims} != expected {(expected_width, expected_height)}."
            )
        times = [frame.time for frame in frames if frame.time is not None]
        if len(times) == len(frames) and any(
            b <= a for a, b in zip(times, times[1:], strict=False)
        ):
            raise AssertionError(f"M17: video PTS not strictly monotonic: {times}")
        first_rgb = frames[0].to_ndarray(format="rgb24")
        pixel_span = int(first_rgb.max()) - int(first_rgb.min())
        if pixel_span < 8:
            raise AssertionError(
                f"M17: decoded video frame looks flat/corrupt (span={pixel_span})."
            )
        audio_samples = 0
        if expect_audio:
            with av.open(str(path)) as audio_container:
                for aframe in audio_container.decode(audio=0):
                    audio_samples += aframe.samples
            if audio_samples <= 0:
                raise AssertionError("M17: video audio stream decoded zero samples.")
    return {
        "width": expected_width,
        "height": expected_height,
        "frames": len(frames),
        "bit_depth": bit_depth,
        "pix_fmt": pix_fmt,
        "video_streams": len(video_streams),
        "audio_streams": len(audio_streams),
        "size_bytes": size_bytes,
    }


def _verify_video_output_ffprobe(
    path: Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_frames: int,
    expected_bit_depth: int,
    expect_audio: bool,
    size_bytes: int,
) -> dict[str, Any]:
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise RuntimeError("Need PyAV or ffprobe on PATH to verify video output.")
    out = subprocess.check_output(
        [
            ffprobe,
            "-v",
            "error",
            "-count_frames",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        stdin=subprocess.DEVNULL,
        text=True,
        timeout=30,
    )
    info = json.loads(out)
    streams = info.get("streams", [])
    video_streams = [s for s in streams if s.get("codec_type") == "video"]
    audio_streams = [s for s in streams if s.get("codec_type") == "audio"]
    if not video_streams:
        raise AssertionError("M17: video output has no video stream.")
    if expect_audio and not audio_streams:
        raise AssertionError("M17: video output lost its audio stream.")
    vs = video_streams[0]
    width, height = int(vs.get("width", 0)), int(vs.get("height", 0))
    if (width, height) != (expected_width, expected_height):
        raise AssertionError(
            f"M17: video dimensions {(width, height)} != expected {(expected_width, expected_height)}."
        )
    pix_fmt = str(vs.get("pix_fmt", ""))
    bit_depth = _bit_depth_from_pix_fmt(pix_fmt)
    if bit_depth != expected_bit_depth:
        raise AssertionError(
            f"M17: video bit depth {bit_depth} (pix_fmt={pix_fmt!r}) != expected {expected_bit_depth}."
        )
    frames = int(vs.get("nb_read_frames") or vs.get("nb_frames") or 0)
    if frames != expected_frames:
        raise AssertionError(f"M17: video frame count {frames} != expected {expected_frames}.")
    return {
        "width": width,
        "height": height,
        "frames": frames,
        "bit_depth": bit_depth,
        "pix_fmt": pix_fmt,
        "video_streams": len(video_streams),
        "audio_streams": len(audio_streams),
        "size_bytes": size_bytes,
    }


def verify_system_video_output(
    path: Path,
    helper: Path,
    *,
    expected_width: int,
    expected_height: int,
    expected_frames: int,
    expect_audio: bool = True,
) -> dict[str, Any]:
    """Assert an H.264 MP4 the system codec helper wrote, as that helper reads it back.

    The licensing-clean media runtime has no H.264 encoder or decoder, so the helper
    (``localsr-media probe``) is the reader that the app itself uses for such a file.
    """
    if not path.is_file() or path.stat().st_size == 0:
        raise AssertionError(f"M17: system video output missing or empty: {path}")
    completed = subprocess.run(
        [str(helper), "probe", str(path)],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    lines = completed.stdout.strip().splitlines()
    if completed.returncode != 0 or not lines:
        raise AssertionError(
            f"M17: {helper.name} could not probe {path.name} (exit {completed.returncode}): "
            f"{completed.stderr.strip()[-2000:]}"
        )
    info = json.loads(lines[-1])
    video = info.get("video") or {}
    if not info.get("readable") or not video.get("decodable"):
        raise AssertionError(f"M17: the system codecs cannot decode the output: {info}")
    if video.get("codec") != "avc1":
        raise AssertionError(f"M17: system video codec {video.get('codec')!r} != 'avc1': {info}")
    dims = (video.get("width"), video.get("height"))
    if dims != (expected_width, expected_height):
        raise AssertionError(
            f"M17: system video dimensions {dims} != expected {(expected_width, expected_height)}."
        )
    if video.get("frames") != expected_frames:
        raise AssertionError(
            f"M17: system video frame count {video.get('frames')} != expected {expected_frames}."
        )
    audio = info.get("audio") or {}
    if expect_audio and not audio.get("decodable"):
        raise AssertionError(f"M17: the system video lost its audio stream: {info}")
    return {
        "width": expected_width,
        "height": expected_height,
        "frames": video["frames"],
        "codec": video["codec"],
        "audio_codec": audio.get("codec"),
        "size_bytes": path.stat().st_size,
    }


def check_neural_engine(devices: list[dict[str, Any]], *, allow_mps_without: bool) -> None:
    """A worker that lists the Apple GPU must have Core ML on it, unless it is an edition
    without the Neural Engine (the Intel Mac edition, whose torch may still see Metal)."""
    mps = next((device for device in devices if device.get("id") == "mps"), None)
    if mps is not None and not mps.get("neural_engine") and not allow_mps_without:
        raise AssertionError("Packaged worker cannot load Core ML (coremltools native module).")


def collect_descendant_pids(root_pid: int) -> list[dict[str, Any]]:
    """Return live (non-zombie) descendant processes of ``root_pid`` for M15 census."""
    try:
        import psutil

        try:
            parent = psutil.Process(root_pid)
        except psutil.NoSuchProcess:
            return []
        survivors: list[dict[str, Any]] = []
        for child in parent.children(recursive=True):
            try:
                if child.status() == psutil.STATUS_ZOMBIE:
                    continue
                survivors.append({"pid": child.pid, "name": child.name()})
            except (psutil.NoSuchProcess, psutil.AccessDenied):
                continue
        return survivors
    except ImportError:
        pass

    if os.name == "posix":
        completed = subprocess.run(
            ["ps", "-eo", "pid=,ppid=,stat=,comm="],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        children_by_ppid: dict[int, list[tuple[int, str, str]]] = {}
        for line in completed.stdout.splitlines():
            parts = line.strip().split(None, 3)
            if len(parts) < 4:
                continue
            try:
                pid, ppid = int(parts[0]), int(parts[1])
            except ValueError:
                continue
            children_by_ppid.setdefault(ppid, []).append((pid, parts[2], parts[3]))
        survivors = []
        stack = [root_pid]
        seen = {root_pid}
        while stack:
            current = stack.pop()
            for pid, stat, comm in children_by_ppid.get(current, ()):
                if pid in seen:
                    continue
                seen.add(pid)
                stack.append(pid)
                if not stat.startswith("Z"):
                    survivors.append({"pid": pid, "name": comm})
        return survivors
    return []


def assert_no_stray_children(
    root_pid: int,
    *,
    phase: str,
    settle_seconds: float = 0.25,
    extra_pids: list[int] | None = None,
) -> None:
    """Assert M15: zero live descendant (or previously observed child) processes remain."""
    deadline = time.monotonic() + max(0.0, settle_seconds)
    while True:
        survivors = collect_descendant_pids(root_pid)
        if extra_pids:
            survivors = _merge_live_pids(survivors, extra_pids)
        if not survivors:
            return
        if time.monotonic() >= deadline:
            raise AssertionError(f"M15: stray child processes alive at {phase}: {survivors}")
        time.sleep(0.05)


def _merge_live_pids(
    survivors: list[dict[str, Any]],
    extra_pids: list[int],
) -> list[dict[str, Any]]:
    seen = {entry["pid"] for entry in survivors}
    merged = list(survivors)
    for pid in extra_pids:
        if pid in seen:
            continue
        if _pid_is_alive(pid):
            seen.add(pid)
            merged.append({"pid": pid, "name": "tracked_child"})
    return merged


def _pid_is_alive(pid: int) -> bool:
    try:
        import psutil

        try:
            proc = psutil.Process(pid)
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except psutil.NoSuchProcess:
            return False
    except ImportError:
        if os.name == "posix":
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return False
            except PermissionError:
                return True
            return True
        return False


class _WorkerSession:
    """Line-delimited JSONL client for exercising a LocalSR worker process."""

    def __init__(self, command: list[str], *, env: dict[str, str], log_path: Path):
        self._stderr_file = log_path.open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._stderr_file,
            text=True,
            encoding="utf-8",
            env=env,
        )
        self.messages: queue.Queue[dict[str, Any]] = queue.Queue()
        self.seen_types: list[str] = []
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        assert self.process.stdout is not None
        for line in self.process.stdout:
            try:
                parsed = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(parsed, dict) and "type" in parsed:
                self.messages.put(parsed)
        self.messages.put({"type": "_process_exit", "data": {}})

    def send(self, msg_type: str, data: dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps({"type": msg_type, "data": data}) + "\n")
        self.process.stdin.flush()

    def wait_for(self, target_type: str, *, timeout: float = 120.0) -> dict[str, Any]:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(
                    f"Timed out waiting for {target_type!r} (seen={self.seen_types[-10:]})"
                )
            try:
                event = self.messages.get(timeout=min(remaining, 1.0))
            except queue.Empty:
                continue
            etype = str(event.get("type", ""))
            self.seen_types.append(etype)
            if etype == target_type:
                return event.get("data", {})
            if etype in {"_process_exit", "job_failed", "protocol_error", "media_probe_failed"}:
                raise AssertionError(f"Worker failed while waiting for {target_type!r}: {event}")

    def close(self, *, timeout: float = 30.0) -> int:
        if self.process.poll() is None:
            try:
                self.send("shutdown_request", {})
            except OSError:
                pass
            try:
                self.process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=10)
        self._reader.join(timeout=5)
        if self.process.stdin is not None:
            self.process.stdin.close()
        if self.process.stdout is not None:
            self.process.stdout.close()
        self._stderr_file.close()
        return self.process.returncode if self.process.returncode is not None else -1


def run_behaviour_check(
    command: list[str],
    *,
    env: dict[str, str] | None = None,
    run_import_check: bool = True,
    timeout: float = 120.0,
    allow_mps_without_neural_engine: bool = False,
    system_video_helper: Path | None = None,
) -> dict[str, Any]:
    """Run the full T2 behaviour suite against ``command`` and return a report dict."""
    with tempfile.TemporaryDirectory(prefix="localsr-behaviour-") as tmp:
        root = Path(tmp)
        work_env = dict(os.environ if env is None else env)
        work_env["LOCALSR_WORK_DIR"] = str(root / "scratch")
        work_env["PYTHONUTF8"] = "1"
        log_path = root / "worker.stderr.log"

        model_path = write_tiny_nerve_safetensors(root / "tiny_nerve_x2.safetensors", scale=2)
        photo_in = write_synthetic_png(root / "input_32x32.png", width=32, height=32)
        photo_out = root / "output_64x64.png"
        video_in = write_synthetic_video(
            root / "input_32x32.mkv", width=32, height=32, frame_count=6, fps=12
        )
        video_out = root / "output_64x64.mkv"
        system_video_out = root / "output_64x64.mp4"
        system_video_report: dict[str, Any] | None = None

        observed_children: list[int] = []
        session = _WorkerSession(command, env=work_env, log_path=log_path)
        worker_pid = session.process.pid
        try:
            session.wait_for("worker_ready", timeout=min(timeout, 90.0))
            session.send("handshake_request", {"protocol_version": 1})
            engine_info = session.wait_for("engine_info", timeout=min(timeout, 60.0))
            features = engine_info.get("features", [])
            if "diagnosis" not in features:
                raise AssertionError(
                    f"Worker does not advertise the 'diagnosis' feature (features={features})."
                )
            session.send("capabilities_request", {})
            caps = session.wait_for("capabilities_info", timeout=min(timeout, 60.0))
            devices = caps.get("devices", [])
            check_neural_engine(devices, allow_mps_without=allow_mps_without_neural_engine)

            # Real tiny photo job on CPU (32x32 -> 64x64)
            session.send("media_probe_request", {"media_path": str(photo_in)})
            photo_probe = session.wait_for("media_info", timeout=30.0)
            if (photo_probe.get("width"), photo_probe.get("height")) != (32, 32):
                raise AssertionError(f"Unexpected photo probe size: {photo_probe}")

            session.send(
                "job_request",
                {
                    "job_id": "t2-photo-cpu",
                    "image_path": str(photo_in),
                    "model_path": str(model_path),
                    "output_path": str(photo_out),
                    "output_format": "png",
                    "output_bit_depth": 8,
                    "jpeg_quality": 95,
                    "preserve_metadata": True,
                    "device": "cpu",
                    "tile_size": 64,
                    "halo": 8,
                    "precision": "fp32",
                    "safe_memory": True,
                    "output_scale": 2,
                },
            )
            session.wait_for("job_started", timeout=30.0)
            session.wait_for("job_completed", timeout=timeout)
            observed_children.extend(c["pid"] for c in collect_descendant_pids(worker_pid))
            photo_report = verify_photo_output(
                photo_out,
                expected_width=64,
                expected_height=64,
                expected_bit_depth=8,
                expected_channels=3,
            )
            assert_no_stray_children(worker_pid, phase="after_photo_job")

            # Real short synthetic video job on CPU (32x32 x 6 frames -> 64x64 x 6 frames)
            session.send("media_probe_request", {"media_path": str(video_in)})
            video_probe = session.wait_for("media_info", timeout=30.0)
            if (video_probe.get("width"), video_probe.get("height")) != (32, 32):
                raise AssertionError(f"Unexpected video probe size: {video_probe}")

            session.send(
                "video_job_request",
                {
                    "job_id": "t2-video-cpu",
                    "video_path": str(video_in),
                    "model_path": str(model_path),
                    "output_video_path": str(video_out),
                    "container": "mkv",
                    "video_codec": "ffv1",
                    "video_bit_depth": 8,
                    "crf": 18,
                    "model_kind": "spandrel_image",
                    "device": "cpu",
                    "tile_size": 64,
                    "halo": 8,
                    "precision": "fp32",
                    "safe_memory": True,
                    "output_scale": 2,
                },
            )
            session.wait_for("job_started", timeout=30.0)
            session.wait_for("video_job_completed", timeout=timeout)
            observed_children.extend(c["pid"] for c in collect_descendant_pids(worker_pid))
            video_report = verify_video_output(
                video_out,
                expected_width=64,
                expected_height=64,
                expected_frames=6,
                expected_bit_depth=8,
                expect_audio=True,
            )
            assert_no_stray_children(worker_pid, phase="after_video_job")

            if system_video_helper is not None:
                # The same clip as H.264 in MP4 with AAC: on macOS only localsr-media
                # encodes it (the media runtime has no H.264 encoder).
                session.send(
                    "video_job_request",
                    {
                        "job_id": "t2-video-system",
                        "video_path": str(video_in),
                        "model_path": str(model_path),
                        "output_video_path": str(system_video_out),
                        "container": "mp4",
                        "video_codec": "h264",
                        "video_bit_depth": 8,
                        "crf": 18,
                        "model_kind": "spandrel_image",
                        "device": "cpu",
                        "tile_size": 64,
                        "halo": 8,
                        "precision": "fp32",
                        "safe_memory": True,
                        "output_scale": 2,
                    },
                )
                session.wait_for("job_started", timeout=30.0)
                session.wait_for("video_job_completed", timeout=timeout)
                observed_children.extend(c["pid"] for c in collect_descendant_pids(worker_pid))
                system_video_report = verify_system_video_output(
                    system_video_out,
                    system_video_helper,
                    expected_width=64,
                    expected_height=64,
                    expected_frames=6,
                )
                assert_no_stray_children(worker_pid, phase="after_system_video_job")
        except Exception:
            session.close(timeout=10.0)
            stderr_tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            if stderr_tail:
                print(stderr_tail, file=sys.stderr)
            raise

        exit_code = session.close(timeout=30.0)
        if exit_code != 0:
            stderr_tail = log_path.read_text(encoding="utf-8", errors="replace")[-4000:]
            if stderr_tail:
                print(stderr_tail, file=sys.stderr)
            raise AssertionError(f"Worker exited with non-zero status {exit_code}.")
        assert_no_stray_children(
            worker_pid,
            phase="after_shutdown",
            extra_pids=observed_children,
        )

        import_checked = False
        if run_import_check:
            imports = subprocess.run(
                [*command, "--import-check"],
                stdin=subprocess.DEVNULL,
                text=True,
                capture_output=True,
                timeout=300,
                check=False,
                env=work_env,
            )
            report: dict[str, Any] = {}
            for line in imports.stdout.splitlines():
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and "checked" in msg:
                    report = msg
            if imports.returncode != 0 or not report.get("checked") or report.get("failed") != {}:
                print(imports.stdout, file=sys.stderr)
                print(imports.stderr, file=sys.stderr)
                raise AssertionError(
                    f"Worker failed --import-check (exit {imports.returncode}, report={report or 'missing'})."
                )
            import_checked = True

        return {
            "passed": True,
            "features": features,
            "video_engines": engine_info.get("video_engines", []),
            "devices": devices,
            "photo": photo_report,
            "video": video_report,
            "system_video": system_video_report,
            "stray_children": 0,
            "import_checked": import_checked,
        }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("worker", type=Path, help="Path to packaged localsr-worker executable")
    parser.add_argument(
        "--source-root",
        type=Path,
        default=None,
        help="Run a Python executable against a source checkout instead of a frozen binary",
    )
    parser.add_argument(
        "--skip-import-check",
        action="store_true",
        help="Skip --import-check (useful when exercising a source interpreter)",
    )
    parser.add_argument(
        "--report",
        type=Path,
        default=None,
        help="Optional path to write the JSON behaviour check report",
    )
    parser.add_argument(
        "--allow-mps-without-neural-engine",
        action="store_true",
        help="Accept MPS reported without Neural Engine / Core ML (Intel Mac edition)",
    )
    parser.add_argument(
        "--system-video-helper",
        type=Path,
        default=None,
        help="macOS: also write an H.264 MP4 through this localsr-media helper and check it",
    )
    args = parser.parse_args(argv)

    worker = args.worker
    if not worker.is_file():
        print(f"Packaged worker not found: {worker}", file=sys.stderr)
        return 2

    env = dict(os.environ)
    if args.source_root is not None:
        env["PYTHONPATH"] = str((args.source_root / "src").resolve())
        command = [str(worker), "-m", "localsr.worker.server"]
        run_import_check = False
    else:
        env.pop("PYTHONPATH", None)
        env.pop("PYTHONHOME", None)
        command = [str(worker)]
        run_import_check = not args.skip_import_check

    try:
        report = run_behaviour_check(
            command,
            env=env,
            run_import_check=run_import_check,
            allow_mps_without_neural_engine=args.allow_mps_without_neural_engine,
            system_video_helper=args.system_video_helper,
        )
    except Exception as error:  # noqa: BLE001
        print(f"Worker behaviour check failed: {error}", file=sys.stderr)
        return 1

    if args.report is not None:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        "Packaged worker behaviour check succeeded "
        f"(photo {report['photo']['width']}x{report['photo']['height']}, "
        f"video {report['video']['width']}x{report['video']['height']}x{report['video']['frames']}f, "
        f"stray_children={report['stray_children']})."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
