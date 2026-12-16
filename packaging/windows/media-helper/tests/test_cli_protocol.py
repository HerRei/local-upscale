"""Windows CI protocol tests for packaging/windows/media-helper (localsr-media.exe).

Runs on Windows CI after `scripts/build_windows_media_helper.py`. Skips cleanly
on non-Windows hosts.
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[4]
FRAME_HEADER = struct.Struct("<qiI")


@pytest.fixture(scope="module")
def win_helper() -> Path:
    if sys.platform != "win32":
        pytest.skip("Windows Media Foundation helper tests run on Windows only")
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_windows_media_helper import build

    return build()


def test_windows_helper_version_and_canencode(win_helper: Path):
    ver = subprocess.run([str(win_helper), "version"], capture_output=True, text=True, check=True)
    info = json.loads(ver.stdout.strip().splitlines()[-1])
    assert info["helper"] == "localsr-media"
    assert info["platform"] == "Windows"
    assert info["stream"] == "localsr-media/1"
    assert info["version"] >= 2

    cap = subprocess.run([str(win_helper), "canencode"], capture_output=True, text=True, check=True)
    caps = json.loads(cap.stdout.strip().splitlines()[-1])
    assert isinstance(caps["h264"], bool)
    assert isinstance(caps["hevc"], bool)
    assert caps["prores"] is False


def test_windows_helper_h264_roundtrip(win_helper: Path, tmp_path: Path):
    out = tmp_path / "roundtrip.mp4"
    width, height, frames = 128, 96, 6
    header = {
        "stream": "localsr-media/1",
        "width": width,
        "height": height,
        "format": "nv12",
        "timescale": 30,
        "full_range": False,
        "color": {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"},
        "fps": 30.0,
    }
    payload = bytes([128] * (width * height + width * (height // 2)))
    stream_bytes = [json.dumps(header).encode("utf-8") + b"\n"]
    for idx in range(frames):
        stream_bytes.append(FRAME_HEADER.pack(idx, 1, len(payload)))
        stream_bytes.append(payload)

    enc = subprocess.run(
        [
            str(win_helper),
            "encode",
            "--output",
            str(out),
            "--codec",
            "h264",
            "--container",
            "mp4",
            "--quality",
            "0.7",
        ],
        input=b"".join(stream_bytes),
        capture_output=True,
        check=True,
    )
    enc_info = json.loads(enc.stdout.decode("utf-8").strip().splitlines()[-1])
    assert enc_info["frames"] == frames
    assert out.is_file() and out.stat().st_size > 0

    probe = subprocess.run(
        [str(win_helper), "probe", str(out)], capture_output=True, text=True, check=True
    )
    pinfo = json.loads(probe.stdout.strip().splitlines()[-1])
    assert pinfo["readable"] is True
    assert pinfo["video"]["width"] == width
    assert pinfo["video"]["height"] == height

    dec = subprocess.run(
        [str(win_helper), "decode", str(out), "--no-audio"],
        capture_output=True,
        check=True,
    )
    first_nl = dec.stdout.index(b"\n")
    dec_hdr = json.loads(dec.stdout[:first_nl].decode("utf-8"))
    assert dec_hdr["stream"] == "localsr-media/1"
    raw = dec.stdout[first_nl + 1 :]
    offset = 0
    decoded_count = 0
    while offset < len(raw):
        _pts, _dur, length = FRAME_HEADER.unpack_from(raw, offset)
        offset += FRAME_HEADER.size
        frame_bytes = raw[offset : offset + length]
        assert len(frame_bytes) == len(payload)
        offset += length
        decoded_count += 1
    assert decoded_count == frames
    assert np.frombuffer(payload, dtype=np.uint8).mean() == 128.0
