"""localsr-media.exe, the Windows Media Foundation helper, against the localsr-media/1 contract.

These tests run the real binary, so they need Windows: on any other system they are
skipped. On Windows they build the helper with CMake and MSVC first (Windows CI has
both) and fail, rather than skip, when it cannot be built or Media Foundation is
missing, because that is exactly what a Windows release must not ship with.
"""

from __future__ import annotations

import json
import struct
import subprocess
import sys
import tempfile
import time
import warnings
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

from localsr.core import system_codecs
from localsr.core.system_codecs import SystemCodecs, SystemCodecsError

ROOT = Path(__file__).resolve().parents[1]
FRAME_HEADER = struct.Struct("<qiI")
STREAM_TAG = "localsr-media/1"

pytestmark = pytest.mark.skipif(
    sys.platform != "win32",
    reason="localsr-media.exe uses Windows Media Foundation; it runs on Windows only "
    "(the Python side is covered with a fake helper in test_windows_media_helper.py)",
)


@pytest.fixture(scope="module")
def win_helper() -> Path:
    sys.path.insert(0, str(ROOT / "scripts"))
    from build_windows_media_helper import DEFAULT_OUTPUT, build

    build()
    return DEFAULT_OUTPUT


def run_json(helper: Path, *arguments: str, stdin: bytes | None = None) -> dict:
    result = subprocess.run(
        [str(helper), *arguments], input=stdin, capture_output=True, timeout=300, check=False
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    return json.loads(result.stdout.decode("utf-8").strip().splitlines()[-1])


def run_failure(helper: Path, *arguments: str, stdin: bytes | None = None) -> str:
    result = subprocess.run(
        [str(helper), *arguments], input=stdin, capture_output=True, timeout=300, check=False
    )
    assert result.returncode != 0
    return result.stderr.decode("utf-8", "replace")


def nv12_frame(width: int, height: int, index: int) -> bytes:
    """A frame whose luma ramps left to right and whose chroma differs per half."""
    luma = np.tile(np.linspace(32, 220, width, dtype=np.float32), (height, 1))
    luma = np.clip(luma + index * 2, 16, 235).astype(np.uint8)
    chroma = np.empty(((height + 1) // 2, ((width + 1) // 2) * 2), dtype=np.uint8)
    chroma[:, 0::2] = 90  # U
    chroma[:, 1::2] = 170  # V
    return luma.tobytes() + chroma.tobytes()


def p010_frame(width: int, height: int) -> bytes:
    luma = np.full((height, width), 512 << 6, dtype="<u2")
    chroma = np.full(((height + 1) // 2, ((width + 1) // 2) * 2), 512 << 6, dtype="<u2")
    return luma.tobytes() + chroma.tobytes()


def frame_stream(header: dict, frames: list[bytes], ticks: int) -> bytes:
    parts = [json.dumps(header).encode("utf-8") + b"\n"]
    for index, payload in enumerate(frames):
        parts.append(FRAME_HEADER.pack(index * ticks, ticks, len(payload)))
        parts.append(payload)
    return b"".join(parts)


def header_for(width: int, height: int, *, fmt: str = "nv12") -> dict:
    return {
        "stream": STREAM_TAG,
        "width": width,
        "height": height,
        "format": fmt,
        "timescale": 30000,
        "full_range": False,
        "color": {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"},
        "fps": 30.0,
    }


def write_tone(path: Path, rate: int = 48000, channels: int = 2, seconds: float = 1.0) -> Path:
    t = np.arange(int(rate * seconds)) / rate
    mono = (np.sin(2 * np.pi * 440 * t) * 8000).astype("<i2")
    data = np.repeat(mono[:, None], channels, axis=1)
    with wave.open(str(path), "wb") as output:
        output.setnchannels(channels)
        output.setsampwidth(2)
        output.setframerate(rate)
        output.writeframes(data.tobytes())
    return path


def decode_all(helper: Path, path: Path, *extra: str) -> tuple[dict, list[tuple[int, int, bytes]]]:
    result = subprocess.run(
        [str(helper), "decode", str(path), *extra], capture_output=True, timeout=300, check=False
    )
    assert result.returncode == 0, result.stderr.decode("utf-8", "replace")
    newline = result.stdout.index(b"\n")
    header = json.loads(result.stdout[:newline].decode("utf-8"))
    raw = result.stdout[newline + 1 :]
    frames = []
    offset = 0
    while offset < len(raw):
        pts, duration, length = FRAME_HEADER.unpack_from(raw, offset)
        offset += FRAME_HEADER.size
        frames.append((pts, duration, raw[offset : offset + length]))
        assert len(frames[-1][2]) == length
        offset += length
    return header, frames


def mp4_boxes(data: bytes):
    """Yield a file or parent box's direct children."""
    offset = 0
    while offset < len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        header_size = 8
        if size == 1:
            size = struct.unpack_from(">Q", data, offset + 8)[0]
            header_size = 16
        elif size == 0:
            size = len(data) - offset
        assert header_size <= size <= len(data) - offset
        yield kind, data[offset + header_size : offset + size]
        offset += size


def mp4_bt709_colr(path: Path) -> bytes:
    """Read the AVC visual sample entry's actual colour box, independently of MF."""
    moov = dict(mp4_boxes(path.read_bytes()))[b"moov"]
    for kind, track in mp4_boxes(moov):
        if kind != b"trak":
            continue
        mdia = dict(mp4_boxes(track))[b"mdia"]
        minf = dict(mp4_boxes(mdia))[b"minf"]
        stbl = dict(mp4_boxes(minf))[b"stbl"]
        stsd = dict(mp4_boxes(stbl))[b"stsd"]
        for name, entry in mp4_boxes(stsd[8:]):
            if name in {b"avc1", b"avc3"}:
                return dict(mp4_boxes(entry[78:]))[b"colr"]
    raise AssertionError("no AVC visual sample entry")


def test_identity_self_test_and_encoder_probe(win_helper: Path):
    info = run_json(win_helper, "version")
    assert info["helper"] == "localsr-media"
    assert info["platform"] == "Windows"
    assert info["stream"] == STREAM_TAG
    assert info["version"] >= 2
    selftest = run_json(win_helper, "selftest")
    assert selftest["ok"] is True, selftest
    assert selftest["decoders"]["h264"] is True
    caps = run_json(win_helper, "canencode")
    assert caps["h264"] is True
    assert isinstance(caps["hevc"], bool)
    assert caps["prores"] is False
    assert run_json(win_helper, "canencode", "--audio-rate", "48000")["aac"] is True
    assert (
        run_json(win_helper, "canencode", "--audio-rate", "44100", "--audio-channels", "1")["aac"]
        is True
    )
    assert run_json(win_helper, "canencode", "--audio-rate", "32000")["aac"] is False


@pytest.mark.parametrize("width,height", [(128, 96), (640, 360), (1920, 1080)])
def test_h264_round_trip_keeps_size_timing_pixels_and_audio(win_helper, tmp_path, width, height):
    """640x360 and 1920x1080 are not multiples of 16: decoders pad the coded height,
    and the helper must still hand back exactly the visible rows and the chroma plane."""
    output = tmp_path / f"h264_{height}.mp4"
    wav = write_tone(tmp_path / "tone.wav")
    frames = [nv12_frame(width, height, index) for index in range(12)]
    encoded = run_json(
        win_helper,
        "encode",
        "--output",
        str(output),
        "--codec",
        "h264",
        "--container",
        "mp4",
        "--quality",
        "0.8",
        "--no-reordering",
        "--audio",
        str(wav),
        stdin=frame_stream({**header_for(width, height), "fps": 30000 / 1001}, frames, 1001),
    )
    assert encoded["frames"] == 12 and encoded["codec"] == "h264"
    probe = run_json(win_helper, "probe", str(output))
    assert probe["readable"] is True
    video = probe["video"]
    assert (video["width"], video["height"]) == (width, height)
    assert video["decodable"] is True
    assert abs(video["nominal_fps"] - 30000 / 1001) < 0.05
    assert video["color"] == {"primaries": "bt709", "transfer": "bt709", "matrix": "bt709"}
    assert mp4_bt709_colr(output) == struct.pack(">4sHHHB", b"nclx", 1, 1, 1, 0)
    assert probe["audio"]["codec"] == "aac" and probe["audio"]["decodable"] is True
    assert len(probe["audio_tracks"]) == 1

    header, decoded = decode_all(win_helper, output, "--audio", str(tmp_path / "back.wav"))
    assert header["stream"] == STREAM_TAG and header["video"] is True
    assert (header["width"], header["height"], header["format"]) == (width, height, "nv12")
    assert len(decoded) == 12
    timescale = header["timescale"]
    starts = [Fraction(pts, timescale) for pts, _duration, _payload in decoded]
    steps = {round(float(b - a), 4) for a, b in zip(starts, starts[1:], strict=False)}
    assert steps == {round(1001 / 30000, 4)}
    luma_size = width * height
    for index, (_pts, _duration, payload) in enumerate(decoded):
        source = np.frombuffer(frames[index], np.uint8).astype(np.int16)
        back = np.frombuffer(payload, np.uint8).astype(np.int16)
        assert np.abs(source[:luma_size] - back[:luma_size]).mean() < 4
        chroma = back[luma_size:]
        assert abs(chroma[0::2].mean() - 90) < 4 and abs(chroma[1::2].mean() - 170) < 4
    audio = header["audio"]
    assert audio["sample_rate"] == 48000 and audio["channels"] == 2
    with wave.open(audio["path"], "rb") as back:
        assert abs(back.getnframes() / 48000 - 1.0) < 0.1


def test_two_soundtracks_become_two_aac_tracks(win_helper, tmp_path):
    output = tmp_path / "two.mp4"
    first = write_tone(tmp_path / "a.wav")
    second = write_tone(tmp_path / "Ton-第二.wav", rate=44100, channels=1)
    frames = [nv12_frame(320, 240, index) for index in range(10)]
    run_json(
        win_helper,
        "encode",
        "--output",
        str(output),
        "--codec",
        "h264",
        "--audio",
        str(first),
        "--audio",
        str(second),
        stdin=frame_stream(header_for(320, 240), frames, 1000),
    )
    probe = run_json(win_helper, "probe", str(output))
    assert [track["channels"] for track in probe["audio_tracks"]] == [2, 1]
    header, decoded = decode_all(win_helper, output, "--audio", str(tmp_path / "out.wav"))
    assert len(header["audio_tracks"]) == 2 and len(decoded) == 10
    assert [track["channels"] for track in header["audio_tracks"]] == [2, 1]
    assert Path(header["audio_tracks"][1]["path"]).name == "out.wav.1.wav"


def test_hevc_is_offered_only_with_an_hevc_encoder(win_helper, tmp_path):
    available = run_json(
        win_helper, "canencode", "--codec", "hevc", "--width", "640", "--height", "360"
    )["hevc"]
    output = tmp_path / "hevc.mp4"
    stream = frame_stream(header_for(640, 360), [nv12_frame(640, 360, i) for i in range(6)], 1000)
    arguments = ("encode", "--output", str(output), "--codec", "hevc")
    if not available:
        assert "HEVC Video Extensions" in run_failure(win_helper, *arguments, stdin=stream)
        return
    assert run_json(win_helper, *arguments, stdin=stream)["frames"] == 6
    probe = run_json(win_helper, "probe", str(output))
    assert probe["video"]["codec"] in {"hvc1", "hev1"}
    _header, decoded = decode_all(win_helper, output, "--no-audio")
    assert len(decoded) == 6


def test_hdr10_export_or_an_actionable_refusal(win_helper, tmp_path):
    available = run_json(
        win_helper,
        "canencode",
        "--codec",
        "hevc",
        "--hdr",
        "PQ",
        "--width",
        "1280",
        "--height",
        "720",
    )["hevc"]
    output = tmp_path / "pq.mp4"
    header = header_for(1280, 720, fmt="p010le")
    header["color"] = {"primaries": "bt2020", "transfer": "smpte2084", "matrix": "bt2020nc"}
    stream = frame_stream(header, [p010_frame(1280, 720)] * 4, 1000)
    # H.265 D.2.28: BT.2020 green, blue, red and D65 in 0.00002 units, then 1000 and
    # 0.005 cd/m2 in 0.0001 units. D.2.35: MaxCLL 1000, MaxFALL 400.
    mastering = "21349baa199608fc8a4839083d134042" + "00989680" + "00000032"
    arguments = (
        "encode",
        "--output",
        str(output),
        "--codec",
        "hevc",
        "--hdr",
        "PQ",
        "--mastering-display",
        mastering,
        "--content-light",
        "03e80190",
    )
    if not available:
        assert "Main 10" in run_failure(win_helper, *arguments, stdin=stream)
        return
    assert run_json(win_helper, *arguments, stdin=stream)["hdr"] == "PQ"
    video = run_json(win_helper, "probe", str(output))["video"]
    assert video["hdr"] == "PQ" and video["bit_depth"] == 10
    assert video["color"]["primaries"] == "bt2020"


def test_formats_windows_does_not_write_are_refused(win_helper, tmp_path):
    stream = frame_stream(header_for(64, 64), [nv12_frame(64, 64, 0)], 1000)
    assert "ProRes" in run_failure(
        win_helper, "encode", "--output", str(tmp_path / "a.mov"), "--codec", "prores", stdin=stream
    )
    assert "MP4" in run_failure(
        win_helper,
        "encode",
        "--output",
        str(tmp_path / "b.mov"),
        "--codec",
        "hevc",
        "--container",
        "mov",
        stdin=stream,
    )
    assert run_json(win_helper, "probe", str(tmp_path / "missing.mp4"))["readable"] is False


def test_localsr_drives_the_real_helper_through_system_codecs(win_helper, tmp_path, monkeypatch):
    from localsr.core.video_io import TimedVideoFrame

    monkeypatch.setenv(system_codecs.ENVIRONMENT_VARIABLE, str(win_helper))
    system_codecs._detected.clear()
    found = system_codecs.detect_system_codecs(refresh=True)
    assert isinstance(found, SystemCodecs) and found.label == "Windows"
    rgb = np.zeros((180, 320, 3), dtype=np.uint8)
    rgb[:, :160] = (200, 40, 40)
    rgb[:, 160:] = (40, 40, 200)
    base = Fraction(1, 30)
    frames = [TimedVideoFrame(i, rgb, Fraction(i, 30), Fraction(1, 30), base) for i in range(15)]
    output = tmp_path / "driven.mp4"
    assert (
        found.encode_frames(frames, output, video_codec="h264", container="mp4", crf=18, fps=30.0)
        == 15
    )
    intermediate = tmp_path / "back.mkv"
    found.convert_source(str(output), intermediate)
    import av

    with av.open(str(intermediate)) as container:
        decoded = [frame.to_ndarray(format="rgb24") for frame in container.decode(video=0)]
    assert len(decoded) == 15
    assert np.abs(decoded[7].astype(int) - rgb.astype(int)).mean() < 8
    with pytest.raises(SystemCodecsError, match="MP4"):
        found.encoder_for("hevc", container="mov")


LONG_CLIP_SECONDS = 120
LONG_CLIP_FPS = 10
LONG_CLIP_SIZE = (640, 360)


def counting_frame(base: np.ndarray, chroma: bytes, index: int) -> bytes:
    """nv12 whose bright bar moves with the frame number, so every frame differs."""
    luma = base.copy()
    x = (index * 7) % (luma.shape[1] - 16)
    luma[:, x : x + 16] = 235
    return luma.tobytes() + chroma


@pytest.fixture(scope="module")
def long_clip(win_helper, tmp_path_factory) -> Path:
    """A 2-minute H.264 MP4 with an AAC soundtrack and a key frame every 2 s."""
    folder = tmp_path_factory.mktemp("long-clip")
    output = folder / "long.mp4"
    wav = write_tone(folder / "tone.wav", seconds=LONG_CLIP_SECONDS)
    width, height = LONG_CLIP_SIZE
    ticks = 30000 // LONG_CLIP_FPS
    base = np.tile(np.linspace(32, 200, width).astype(np.uint8), (height, 1))
    chroma = np.full(((height + 1) // 2, width), 128, dtype=np.uint8).tobytes()
    errors_path = folder / "encode.err"
    command = [str(win_helper), "encode", "--output", str(output), "--codec", "h264"]
    command += ["--container", "mp4", "--quality", "0.5", "--no-reordering", "--audio", str(wav)]
    with errors_path.open("wb") as errors:
        process = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors
        )
        try:
            with process.stdin as pipe:
                header = {**header_for(width, height), "fps": float(LONG_CLIP_FPS)}
                pipe.write(json.dumps(header).encode("utf-8") + b"\n")
                for index in range(LONG_CLIP_SECONDS * LONG_CLIP_FPS):
                    payload = counting_frame(base, chroma, index)
                    pipe.write(FRAME_HEADER.pack(index * ticks, ticks, len(payload)))
                    pipe.write(payload)
        except OSError:
            pass  # the helper stopped reading; its message is in encode.err
        process.stdout.read()
        process.wait(timeout=300)
    assert process.returncode == 0, errors_path.read_text(encoding="utf-8", errors="replace")
    return output


def decode_timed(
    helper: Path, path: Path, keep: tuple[float, float], *extra: str
) -> tuple[dict, list[int], dict[int, bytes], float]:
    """Decode through a pipe: the header, every frame's pts, the payloads whose pts lies
    in ``keep`` (seconds), and how long the helper took."""
    started = time.perf_counter()
    errors = tempfile.TemporaryFile()
    process = subprocess.Popen(
        [str(helper), "decode", str(path), *extra],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=errors,
    )
    with errors, process.stdout as stream:
        header = json.loads(stream.readline().decode("utf-8"))
        low, high = (round(edge * header["timescale"]) for edge in keep)
        stamps: list[int] = []
        kept: dict[int, bytes] = {}
        while record := stream.read(FRAME_HEADER.size):
            pts, _duration, length = FRAME_HEADER.unpack(record)
            payload = stream.read(length)
            assert len(payload) == length
            stamps.append(pts)
            if low <= pts < high:
                kept[pts] = payload
        code = process.wait(timeout=300)
        errors.seek(0)
        assert code == 0, errors.read().decode("utf-8", "replace")
    return header, stamps, kept, time.perf_counter() - started


def test_a_time_window_decodes_only_its_frames_and_soundtrack(win_helper, long_clip, tmp_path):
    """A 10 s preview window from the middle of a long clip: the same frames, pixels and
    timestamps the whole decode has there, and nothing else (the helper seeks)."""
    window = (60.0, 70.0)
    whole_header, whole, inside, whole_seconds = decode_timed(
        win_helper, long_clip, window, "--audio", str(tmp_path / "whole.wav")
    )
    header, stamps, frames, window_seconds = decode_timed(
        win_helper,
        long_clip,
        window,
        "--audio",
        str(tmp_path / "window.wav"),
        "--start-seconds",
        "60",
        "--duration-seconds",
        "10",
    )
    # The helper starts in a fixed time (process, Media Foundation, the reader) that dominates
    # on a fast runner (CI: whole clip 0.91 s). Time a 0.5 s decode as that baseline and
    # compare only what is left, so the check still catches a helper that decodes everything.
    _h, _s, _f, startup_seconds = decode_timed(
        win_helper,
        long_clip,
        (0.0, 0.5),
        "--audio",
        str(tmp_path / "startup.wav"),
        "--start-seconds",
        "0",
        "--duration-seconds",
        "0.5",
    )
    timing = (
        f"localsr-media, a 10 s window from the middle of a {LONG_CLIP_SECONDS} s clip: "
        f"{window_seconds:.2f} s; the whole clip: {whole_seconds:.2f} s; "
        f"a 0.5 s decode: {startup_seconds:.2f} s"
    )
    assert len(whole) == LONG_CLIP_SECONDS * LONG_CLIP_FPS, timing
    assert header["timescale"] == whole_header["timescale"]
    assert len(inside) == 10 * LONG_CLIP_FPS, timing
    assert stamps == sorted(inside), timing
    assert all(frames[pts] == inside[pts] for pts in stamps), timing
    audio = header["audio"]
    with wave.open(audio["path"], "rb") as back:
        seconds = back.getnframes() / back.getframerate()
    assert abs(audio["start"] - 60.0) < 0.1 and abs(seconds - 10.0) < 0.2, (audio, seconds, timing)
    assert window_seconds - startup_seconds < (whole_seconds - startup_seconds) * 0.6, timing
    # The timing goes to the warnings summary of the CI log.
    warnings.warn(timing, stacklevel=1)


def test_unknown_or_incomplete_options_are_refused(win_helper, long_clip, tmp_path):
    def refusal(*arguments: str) -> str:
        return run_failure(win_helper, *arguments, stdin=b"")

    source = str(long_clip)
    assert "no option --start-second" in refusal(
        "decode", source, "--max-frames", "1", "--no-audio", "--start-second", "5"
    )
    assert "go together" in refusal(
        "decode", source, "--max-frames", "1", "--no-audio", "--start-seconds", "5"
    )
    assert "no option --sar" in refusal(
        "encode", "--output", str(tmp_path / "x.mp4"), "--codec", "h264", "--sar", "1:1"
    )
    assert "no option --no-video" in refusal("probe", source, "--no-video")


def test_adapter_choice_is_reported(win_helper, monkeypatch):
    monkeypatch.delenv("LOCALSR_MEDIA_ADAPTER", raising=False)
    default = run_json(win_helper, "selftest")
    assert "adapter" in default
    software = run_json(win_helper, "selftest", "--software")
    assert software["ok"] is True and software["encode"]["hardware"] is False


# Lane 506: the soundtrack after the picture (lane 394's mux, P5b-2) and the late PQ light
# levels (P5b-1) on Windows.


def packets(path: Path) -> dict[str, list[list[tuple]]]:
    """Every compressed packet of every stream, by kind: time (pts, dts, duration in
    seconds), size, an MD5 of the data and the key-frame flag."""
    import hashlib

    import av

    with av.open(str(path)) as container:
        streams = [(stream.index, stream.type) for stream in container.streams]
        found: dict[int, list[tuple]] = {index: [] for index, _kind in streams}
        for packet in container.demux():
            if not packet.size:
                continue
            base = packet.stream.time_base

            def seconds(value, base=base):
                return None if value is None else Fraction(value) * base

            found[packet.stream.index].append(
                (
                    seconds(packet.pts),
                    seconds(packet.dts),
                    seconds(packet.duration),
                    packet.size,
                    hashlib.md5(bytes(packet)).hexdigest(),
                    packet.is_keyframe,
                )
            )
    result: dict[str, list[list[tuple]]] = {}
    for index, kind in streams:
        result.setdefault(kind, []).append(found[index])
    return result


def ffmpeg_tools() -> tuple[str, str]:
    import shutil

    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if ffmpeg is None or ffprobe is None:
        # windows-real-checks.yml installs FFmpeg and fails when these tests skip.
        pytest.skip("needs FFmpeg (libx265) to make the HEVC clips and ffprobe to read them")
    return ffmpeg, ffprobe


def ffprobe_json(ffprobe: str, path: Path, *arguments: str) -> dict:
    return json.loads(
        subprocess.run(
            [ffprobe, "-v", "error", *arguments, "-of", "json", str(path)],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )


def with_hdr10_boxes(movie: bytes) -> bytes:
    """``movie`` (FFmpeg's, moov last) with mdcv and clli in its HEVC sample entry: the
    values of the x265 SEI (BT.2020 G, B, R and D65 in 0.00002, 1000 and 0.005 cd/m2 in
    0.0001; MaxCLL 1000, MaxFALL 400), as VideoToolbox writes them."""
    mdcv = struct.pack(
        ">I4s8HII",
        32,
        b"mdcv",
        13250,
        34500,
        7500,
        3000,
        34000,
        16000,
        15635,
        16450,
        10_000_000,
        50,
    )
    clli = struct.pack(">I4sHH", 12, b"clli", 1000, 400)
    added = mdcv + clli

    def grow(data: bytes, path: list[bytes]) -> bytes:
        offset = 0
        while offset < len(data):
            size, kind = struct.unpack_from(">I4s", data, offset)
            if kind == path[0]:
                body = data[offset + 8 : offset + size]
                if len(path) == 1:  # the hvc1 entry: append to its child boxes
                    body += added
                elif kind == b"stsd":
                    body = body[:8] + grow(body[8:], path[1:])
                else:
                    body = grow(body, path[1:])
                return (
                    data[:offset]
                    + struct.pack(">I4s", len(body) + 8, kind)
                    + body
                    + data[offset + size :]
                )
            offset += size
        raise AssertionError(f"no {path[0]!r} box")

    path = [b"moov", b"trak", b"mdia", b"minf", b"stbl", b"stsd", b"hvc1"]
    moov = movie.rindex(b"moov") - 4
    assert struct.unpack_from(">I", movie, moov)[0] == len(movie) - moov, "moov must come last"
    return movie[:moov] + grow(movie[moov:], path)


@pytest.mark.parametrize("software", [False, True])
def test_mux_adds_the_soundtracks_encode_would_have(win_helper, tmp_path, software):
    """The picture alone, then ``mux``: the same file, packet for packet in every
    stream, as ``encode`` writes with the WAVs from the start. 640x360 with B-frames
    (the master route allows them) and two soundtracks, one of them 44.1 kHz mono."""
    width, height = 640, 360
    first = write_tone(tmp_path / "a.wav", seconds=1.2)
    second = write_tone(tmp_path / "Ton-第二.wav", rate=44100, channels=1, seconds=0.8)
    stream = frame_stream(
        header_for(width, height), [nv12_frame(width, height, i) for i in range(30)], 1000
    )
    device = ("--software",) if software else ()
    common = ("--codec", "h264", "--container", "mp4", "--quality", "0.7", *device)
    together = tmp_path / "together.mp4"
    picture = tmp_path / "picture.mp4"
    muxed = tmp_path / "muxed.mp4"
    audio = ("--audio", str(first), "--audio", str(second))
    encoded = run_json(
        win_helper, "encode", "--output", str(together), *common, *audio, stdin=stream
    )
    alone = run_json(win_helper, "encode", "--output", str(picture), *common, stdin=stream)
    assert encoded["encoder"] == alone["encoder"]
    result = run_json(
        win_helper,
        "mux",
        "--video",
        str(picture),
        "--output",
        str(muxed),
        "--container",
        "mp4",
        *audio,
    )
    assert result["audio_tracks"] == 2
    expected, actual = packets(together), packets(muxed)
    assert list(actual) == ["video", "audio"] and len(actual["audio"]) == 2
    assert actual == expected
    assert actual["video"] == packets(picture)["video"]
    probe = run_json(win_helper, "probe", str(muxed))
    assert [track["channels"] for track in probe["audio_tracks"]] == [2, 1]
    assert all(track["decodable"] for track in probe["audio_tracks"])
    assert mp4_bt709_colr(muxed) == mp4_bt709_colr(together)
    header, decoded = decode_all(win_helper, muxed, "--audio", str(tmp_path / "back.wav"))
    assert len(decoded) == 30 and len(header["audio_tracks"]) == 2
    with wave.open(header["audio_tracks"][0]["path"], "rb") as back:
        assert abs(back.getnframes() / back.getframerate() - 1.2) < 0.05
    assert not Path(str(muxed) + ".soundtrack.mp4").exists()


def test_mux_keeps_ffmpeg_hevc_hdr10_and_h264_pictures_as_they_are(win_helper, tmp_path):
    """``mux`` copies the picture's samples, timing, edit list and sample description
    (parameter sets, colour, HDR10 boxes); no video transform runs, so HEVC works without
    the HEVC Video Extensions. Clips from FFmpeg: H.264 with B-frames, 8-bit HEVC, and
    10-bit HDR10 HEVC with the mastering display and content light level both in SEI and
    in the sample entry. ffprobe checks the sound and the HDR10 metadata."""
    ffmpeg, ffprobe = ffmpeg_tools()
    source = ["-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25:duration=2"]
    hdr10 = (
        "hdr10=1:repeat-headers=1:colorprim=bt2020:transfer=smpte2084:colormatrix=bt2020nc:"
        "master-display=G(13250,34500)B(7500,3000)R(34000,16000)WP(15635,16450)L(10000000,50):"
        "max-cll=1000,400:log-level=error"
    )
    clips = {
        "h264": ["-c:v", "libx264", "-bf", "2", "-pix_fmt", "yuv420p"],
        "hevc": ["-c:v", "libx265", "-x265-params", "log-level=error", "-pix_fmt", "yuv420p"],
        "hdr10": [
            "-c:v",
            "libx265",
            "-pix_fmt",
            "yuv420p10le",
            "-color_primaries",
            "bt2020",
            "-color_trc",
            "smpte2084",
            "-colorspace",
            "bt2020nc",
            "-x265-params",
            hdr10,
        ],
    }
    wav = write_tone(tmp_path / "tone.wav", seconds=2.0)
    for name, codec in clips.items():
        made = tmp_path / f"{name}-made.mp4"
        subprocess.run(
            [
                ffmpeg,
                "-v",
                "error",
                "-y",
                *source,
                *codec,
                "-tag:v",
                "hvc1" if name != "h264" else "avc1",
                str(made),
            ],
            check=True,
        )
        picture = tmp_path / f"{name}.mp4"
        picture.write_bytes(
            with_hdr10_boxes(made.read_bytes()) if name == "hdr10" else made.read_bytes()
        )
        output = tmp_path / f"{name}-sound.mp4"
        run_json(
            win_helper, "mux", "--video", str(picture), "--output", str(output), "--audio", str(wav)
        )
        before, after = packets(picture), packets(output)
        assert after["video"] == before["video"], name
        assert len(after["audio"]) == 1 and after["audio"][0], name
        streams = {
            item["codec_type"]: item
            for item in ffprobe_json(ffprobe, output, "-show_streams")["streams"]
        }
        original = ffprobe_json(ffprobe, picture, "-show_streams")["streams"][0]
        video, sound = streams["video"], streams["audio"]
        assert sound["codec_name"] == "aac" and int(sound["sample_rate"]) == 48000, name
        # In sync: both start where the picture starts, and the sound lasts as long as the WAV.
        assert float(video["start_time"]) == pytest.approx(float(original["start_time"]), abs=1e-3)
        assert float(sound["start_time"]) == pytest.approx(0.0, abs=1e-3), name
        assert float(sound["duration"]) == pytest.approx(2.0, abs=0.05), name
        for tag in (
            "codec_name",
            "codec_tag_string",
            "pix_fmt",
            "color_transfer",
            "color_primaries",
        ):
            assert video.get(tag) == original.get(tag), (name, tag)
        if name != "hdr10":
            continue
        side = {item["side_data_type"]: item for item in video.get("side_data_list", [])}
        light = side["Content light level metadata"]
        assert (light["max_content"], light["max_average"]) == (1000, 400)
        mastering = side["Mastering display metadata"]
        assert mastering["max_luminance"] == "10000000/10000"
        assert mastering["min_luminance"] == "50/10000"
        first = ffprobe_json(
            ffprobe, output, "-select_streams", "v", "-read_intervals", "%+#1", "-show_frames"
        )["frames"][0]
        in_band = {item["side_data_type"] for item in first.get("side_data_list", [])}
        assert {"Mastering display metadata", "Content light level metadata"} <= in_band

    # A movie whose header comes first (FFmpeg's faststart) would need every chunk offset
    # moved; the helper says so instead of writing a broken file.
    faststart = tmp_path / "faststart.mp4"
    subprocess.run(
        [
            ffmpeg,
            "-v",
            "error",
            "-y",
            "-i",
            str(tmp_path / "h264.mp4"),
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            str(faststart),
        ],
        check=True,
    )
    assert "header at the end" in run_failure(
        win_helper,
        "mux",
        "--video",
        str(faststart),
        "--output",
        str(tmp_path / "x.mp4"),
        "--audio",
        str(wav),
    )


def test_mux_refuses_what_it_cannot_write(win_helper, tmp_path):
    picture = tmp_path / "picture.mp4"
    run_json(
        win_helper,
        "encode",
        "--output",
        str(picture),
        "--codec",
        "h264",
        stdin=frame_stream(header_for(64, 64), [nv12_frame(64, 64, i) for i in range(3)], 1000),
    )
    wav = write_tone(tmp_path / "tone.wav", seconds=0.2)
    out = str(tmp_path / "out.mp4")
    assert "needs --audio" in run_failure(
        win_helper, "mux", "--video", str(picture), "--output", out
    )
    assert "MP4" in run_failure(
        win_helper,
        "mux",
        "--video",
        str(picture),
        "--output",
        out,
        "--container",
        "mov",
        "--audio",
        str(wav),
    )
    assert "no option --codec" in run_failure(
        win_helper,
        "mux",
        "--video",
        str(picture),
        "--output",
        out,
        "--codec",
        "h264",
        "--audio",
        str(wav),
    )
    not_mp4 = tmp_path / "picture.txt"
    not_mp4.write_bytes(b"not a movie at all")
    assert "localsr-media:" in run_failure(
        win_helper, "mux", "--video", str(not_mp4), "--output", out, "--audio", str(wav)
    )
    assert "32000" in run_failure(
        win_helper,
        "mux",
        "--video",
        str(picture),
        "--output",
        out,
        "--audio",
        str(write_tone(tmp_path / "32k.wav", rate=32000, seconds=0.2)),
    )
    assert not Path(out + ".soundtrack.mp4").exists()


def ffv1_source_with_late_sound(path: Path) -> Path:
    """A 1 s FFV1 picture (25 fps, 128x96) and a 2 s FLAC tone that starts 0.24 s in,
    written with LocalSR's own media runtime (no FFmpeg needed)."""
    import av

    rate = 48000
    with av.open(str(path), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=25)
        video.width, video.height, video.pix_fmt = 128, 96, "yuv420p"
        sound = container.add_stream("flac", rate=rate)
        sound.codec_context.layout = "stereo"
        ramp = np.tile(np.linspace(20, 230, 128, dtype=np.float32), (96, 1))
        for index in range(25):
            rgb = np.stack([ramp, np.roll(ramp, index * 4, axis=1), ramp[::-1]], axis=2)
            frame = av.VideoFrame.from_ndarray(rgb.astype(np.uint8), format="rgb24")
            frame.pts = index
            for packet in video.encode(frame.reformat(format="yuv420p")):
                container.mux(packet)
        t = np.arange(2 * rate) / rate
        tone = (np.sin(2 * np.pi * 440 * t) * 0.3).astype(np.float32)
        start = round(0.24 * rate)
        for offset in range(0, len(tone), 4800):
            chunk = tone[offset : offset + 4800]
            frame = av.AudioFrame.from_ndarray(
                np.stack([chunk, chunk], axis=1).reshape(1, -1), format="flt", layout="stereo"
            )
            frame.sample_rate = rate
            frame.pts = start + offset
            for packet in sound.encode(frame):
                container.mux(packet)
        for stream in (video, sound):
            for packet in stream.encode():
                container.mux(packet)
    return path


@pytest.fixture
def windows_bridge(win_helper, monkeypatch):
    from localsr.core.media_bridge import MediaBridge

    monkeypatch.setenv(system_codecs.ENVIRONMENT_VARIABLE, str(win_helper))
    for cache in (
        system_codecs._detected,
        system_codecs._encode_probe,
        system_codecs._audio_encode_probe,
        system_codecs._late_light_probe,
    ):
        cache.clear()
    found = system_codecs.detect_system_codecs(refresh=True)
    assert isinstance(found, SystemCodecs) and found.label == "Windows"
    return MediaBridge(system=found)


def test_a_trimmed_windows_export_with_sound_skips_the_master_and_matches_it(
    windows_bridge, tmp_path, monkeypatch
):
    """P5b-2 on Windows: a trimmed H.264 export with sound streams its pictures and the
    helper adds the soundtrack afterwards; picture and sound match the FFV1-master route
    packet for packet (the same trimmed, aligned window), and no master is written."""
    import av

    from localsr.core import video_io
    from localsr.core.video_io import decode_timed_frames, encode_video

    source = ffv1_source_with_late_sound(tmp_path / "source.mkv")
    selected = list(decode_timed_frames(str(source)))[4:16]
    options = dict(
        fps=25,
        width=128,
        height=96,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=windows_bridge,
        whole_clip=False,
    )
    master = tmp_path / "master.mp4"
    stream = tmp_path / "stream.mp4"
    encode_video(iter(selected), str(master), **options)

    def reject_master(*args, **kwargs):
        pytest.fail("a Windows export with sound wrote an FFV1 master")

    monkeypatch.setattr(video_io, "_master_export", reject_master)
    encode_video(iter(selected), str(stream), stream_to_system=True, **options)
    expected, actual = packets(master), packets(stream)
    assert list(actual) == ["video", "audio"]
    assert actual == expected

    # The packets' summed lengths (priming included, in the track's time base: its sample
    # rate in MP4), not decoded samples: the release's licensing-clean media runtime has no
    # AAC decoder (Media Foundation decodes it on Windows), and without one PyAV's stream
    # has no codec context, so windows-installers.yml's "Verify Windows system media
    # codecs" could neither decode nor read the rate. Both files are counted the same way.
    def sound(path):
        with av.open(str(path)) as container:
            audio = container.streams.audio[0]
            length = sum(packet.duration for packet in container.demux(audio) if packet.size)
            return length, float(audio.duration * audio.time_base)

    length, seconds = sound(stream)
    assert length > 0
    assert (length, seconds) == sound(master)
    # 12 frames (0.48 s) from 0.16 s; the sound (from 0.24 s) is padded to the picture's
    # start. Media Foundation's AAC adds its encoder delay and end padding (about 0.1 s).
    assert 0.46 <= seconds <= 0.62, seconds


def test_a_whole_clip_windows_export_with_keep_partial_encodes_mono_44100_aac(
    windows_bridge, tmp_path
):
    """WP-24 / PA-19 on real Windows: a whole-clip H.264 MP4 export with worker keep_partial
    and mono 44.1 kHz FLAC (the intermediate of a system-decoded MP4) writes AAC 44100 Hz
    mono via localsr-media.exe instead of remuxing FLAC into MP4."""
    import threading

    import av

    from localsr.core.video_io import decode_timed_frames, encode_video

    rate = 44100
    source = tmp_path / "mono441.mkv"
    with av.open(str(source), "w", format="matroska") as container:
        video = container.add_stream("ffv1", rate=25)
        video.width, video.height, video.pix_fmt = 128, 96, "yuv420p"
        sound = container.add_stream("flac", rate=rate)
        sound.codec_context.layout = "mono"
        ramp = np.tile(np.linspace(20, 230, 128, dtype=np.float32), (96, 1))
        for index in range(25):
            rgb = np.stack([ramp, np.roll(ramp, index * 4, axis=1), ramp[::-1]], axis=2)
            frame = av.VideoFrame.from_ndarray(rgb.astype(np.uint8), format="rgb24")
            frame.pts = index
            for packet in video.encode(frame.reformat(format="yuv420p")):
                container.mux(packet)
        t = np.arange(rate) / rate
        tone = (np.sin(2 * np.pi * 440 * t) * 0.3).astype(np.float32)
        for offset in range(0, len(tone), 4410):
            chunk = tone[offset : offset + 4410].reshape(1, -1)
            frame = av.AudioFrame.from_ndarray(chunk, format="flt", layout="mono")
            frame.sample_rate = rate
            frame.pts = offset
            for packet in sound.encode(frame):
                container.mux(packet)
        for stream in (video, sound):
            for packet in stream.encode():
                container.mux(packet)

    frames = list(decode_timed_frames(str(source)))
    output = tmp_path / "whole_mono441.mp4"
    encode_video(
        iter(frames),
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=windows_bridge,
        stream_to_system=True,
        whole_clip=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
    )
    info = windows_bridge.system.probe(str(output))
    assert info["audio"]["codec"] == "aac"
    assert int(info["audio"]["sample_rate"]) == 44100
    assert int(info["audio"]["channels"]) == 1


def test_late_pq_light_on_windows_streams_only_where_the_probe_allows_it(
    windows_bridge, tmp_path, monkeypatch
):
    """P5b-1 on Windows: the same placeholder probe as the Mac's decides. With a HEVC
    Main 10 encoder whose content light level sits only in the movie's clli box, a
    late-measured PQ export streams and writes the measured MaxCLL/MaxFALL; otherwise
    (hosted runners have no HEVC encoder at all) the probe says no and the engine keeps
    the master route."""
    from localsr.core import video_io
    from localsr.core.sdr_to_hdr import ContentLight, HdrMetadata
    from localsr.core.video_io import TimedVideoFrame, _streams_to_system_pictures, encode_video

    system = windows_bridge.system
    main10 = system.can_encode("hevc", hdr=True, video_bit_depth=10)
    finalizable = system.content_light_finalizable()
    assert main10 or finalizable is False
    assert (
        _streams_to_system_pictures(
            windows_bridge,
            "hevc",
            "mp4",
            "PQ",
            10,
            128,
            96,
            audio_source=None,
            fps=25,
            late_light=True,
        )
        is finalizable
    )
    if not finalizable:
        return
    light = ContentLight()
    metadata = HdrMetadata(light)
    rng = np.random.default_rng(506)
    levels = [(200, 100), (620, 150), (300, 90)]

    def frames():
        for index, (cll, fall) in enumerate(levels):
            light.max_cll = max(light.max_cll, cll)
            light.max_fall = max(light.max_fall, fall)
            yield TimedVideoFrame(
                index,
                rng.random((96, 128, 3), dtype=np.float32) * 0.6,
                Fraction(index, 25),
                Fraction(1, 25),
                Fraction(1, 25),
            )

    monkeypatch.setattr(
        video_io, "_master_export", lambda *a, **k: pytest.fail("late PQ light wrote a master")
    )
    output = tmp_path / "pq.mp4"
    encode_video(
        frames(),
        str(output),
        fps=25,
        width=128,
        height=96,
        video_codec="hevc",
        container_format="mp4",
        hdr_format="PQ",
        hdr_metadata=metadata,
        external_ffmpeg=windows_bridge,
        stream_to_system=True,
    )
    movie = output.read_bytes()
    at = movie.index(b"clli")
    assert struct.unpack(">HH", movie[at + 4 : at + 8]) == (620, 150)


def write_surround_impulses(path: Path, rate: int = 48000) -> list[int]:
    """A 5.1 WAV (WAVE_FORMAT_EXTENSIBLE, mask 0x3F: L R C LFE BL BR) with one burst per
    channel at its own time: 1 kHz, and 80 Hz for the LFE, which AAC low-passes."""
    channels, length = 6, rate * 2
    starts = [4800 + index * 12000 for index in range(channels)]
    data = np.zeros((length, channels), dtype="<i2")
    for index, start in enumerate(starts):
        frequency = 80 if index == 3 else 1000
        t = np.arange(rate // 20) / rate
        data[start : start + len(t), index] = (np.sin(2 * np.pi * frequency * t) * 16000).astype(
            "<i2"
        )
    body = struct.pack("<HHIIHH", 0xFFFE, channels, rate, rate * channels * 2, channels * 2, 16)
    body += struct.pack("<HHI", 22, 16, 0x3F) + bytes.fromhex("0100000000001000800000aa00389b71")
    payload = data.tobytes()
    path.write_bytes(
        b"RIFF"
        + struct.pack("<I", 4 + 8 + len(body) + 8 + len(payload))
        + b"WAVEfmt "
        + struct.pack("<I", len(body))
        + body
        + b"data"
        + struct.pack("<I", len(payload))
        + payload
    )
    return starts


def read_wav(path: Path) -> tuple[int, int, int, np.ndarray]:
    """(format tag, channels, channel mask, samples) of a 16-bit WAV, extensible included."""
    data = path.read_bytes()
    offset, tag, channels, mask = 12, 0, 0, 0
    while offset < len(data):
        kind, size = data[offset : offset + 4], struct.unpack_from("<I", data, offset + 4)[0]
        if kind == b"fmt ":
            tag, channels = struct.unpack_from("<HH", data, offset + 8)
            if size >= 40:
                mask = struct.unpack_from("<I", data, offset + 28)[0]
        elif kind == b"data":
            samples = np.frombuffer(data[offset + 8 : offset + 8 + size], dtype="<i2")
            return tag, channels, mask, samples.reshape(-1, channels)
        offset += 8 + size + (size & 1)
    raise AssertionError("no data chunk")


def test_surround_keeps_its_channels_through_aac_and_back(win_helper, tmp_path):
    # T26 / PA-31: the AAC writer takes 6 channels, and decode no longer mixes them down.
    six = tmp_path / "six.wav"
    starts = write_surround_impulses(six)
    takes_six = bool(
        run_json(win_helper, "canencode", "--audio-rate", "48000", "--audio-channels", "6")["aac"]
    )
    system = SystemCodecs(str(win_helper), 2, label="Windows")
    assert system.can_encode_audio(48000, 6) is takes_six
    assert system.wav_layout(48000, 6) == ("5.1" if takes_six else "stereo")
    if not takes_six:
        # This Windows writes at most stereo AAC: LocalSR then hands the helper stereo.
        return
    output = tmp_path / "surround.mp4"
    frames = [nv12_frame(320, 240, index) for index in range(60)]
    run_json(
        win_helper,
        "encode",
        "--output",
        str(output),
        "--codec",
        "h264",
        "--audio",
        str(six),
        stdin=frame_stream(header_for(320, 240), frames, 1000),
    )
    assert [
        track["channels"] for track in run_json(win_helper, "probe", str(output))["audio_tracks"]
    ] == [6]
    header, _ = decode_all(win_helper, output, "--no-video", "--audio", str(tmp_path / "back.wav"))
    track = header["audio_tracks"][0]
    tag, channels, mask, samples = read_wav(Path(track["path"]))
    assert (tag, channels, track["channels"]) == (0xFFFE, 6, 6)
    assert mask == 0x3F
    # Each burst comes back on its own channel (the encoder adds a short delay).
    for index, start in enumerate(starts):
        window = np.abs(samples[start : start + 9000].astype(np.int32))
        loudest = window.max(axis=0)
        assert int(np.argmax(loudest)) == index, (index, loudest.tolist())
