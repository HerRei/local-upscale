"""The Windows Media Foundation helper (localsr-media.exe) as LocalSR drives it.

A small fake helper stands in for the real program here, so the Python side is
tested on every platform. ``test_windows_media_helper_protocol.py`` runs the real
binary on Windows, and the cross-build test below compiles it with mingw-w64
wherever that toolchain is installed.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import wave
from pathlib import Path

import av
import numpy as np
import pytest

from localsr.core import media_bridge, system_codecs
from localsr.core.external_ffmpeg import ExternalFFmpegError
from localsr.core.media_bridge import MediaBridge, automatic_video_codec
from localsr.core.system_codecs import SystemCodecs, SystemCodecsError

ROOT = Path(__file__).resolve().parents[1]

FAKE_HELPER = r"""
import json, os, sys

config = json.load(open(os.environ["FAKE_MEDIA_HELPER_CONFIG"], encoding="utf-8"))
arguments = sys.argv[1:]
with open(config["log"], "a", encoding="utf-8") as log:
    log.write(json.dumps(arguments) + "\n")
command = arguments[0] if arguments else ""
options = {}
index = 1
while index < len(arguments):
    item = arguments[index]
    if item.startswith("--") and index + 1 < len(arguments) and not arguments[index + 1].startswith("--"):
        options[item[2:]] = arguments[index + 1]
        index += 2
    else:
        options[item[2:]] = True
        index += 1


def answer(payload, code=0, error=""):
    if error:
        sys.stderr.write(error + "\n")
    if payload is not None:
        sys.stdout.write(json.dumps(payload) + "\n")
    sys.exit(code)


if command == "version":
    answer({"helper": "localsr-media", "platform": config["platform"],
            "stream": "localsr-media/1", "version": config.get("version", 2)})
if command == "selftest" and "selftest" in config:
    result = config["selftest"]
    answer(result, 0 if result.get("ok") else 1, "" if result.get("ok") else result.get("reason", ""))
if command == "canencode":
    result = {"prores": False}
    if "audio-rate" in options:
        result["aac"] = int(options["audio-rate"]) in config.get("aac_rates", [44100, 48000])
    else:
        width, height = int(options.get("width", 1920)), int(options.get("height", 1080))
        limit = config.get("max_pixels", 4096 * 2304)
        for codec in ([options["codec"]] if "codec" in options else ["h264", "hevc"]):
            ok = bool(config.get("encoders", {}).get(codec, False)) and width * height <= limit
            if "hdr" in options or options.get("bit-depth") == "10":
                ok = ok and codec == "hevc" and bool(config.get("main10", False))
            result[codec] = ok
    answer(result)
answer(None, 1, "localsr-media: unknown command " + command)
"""


@pytest.fixture(autouse=True)
def _fresh_detection():
    """Every test detects the helper anew; the caches are per process."""
    caches = (
        system_codecs._detected,
        system_codecs._encode_probe,
        system_codecs._audio_encode_probe,
        system_codecs._late_light_probe,
    )
    for cache in caches:
        cache.clear()
    yield
    for cache in caches:
        cache.clear()


class FakeHelper:
    def __init__(self, directory: Path) -> None:
        self.directory = directory
        self.log = directory / "calls.jsonl"
        self.config = directory / "config.json"
        script = directory / "fake_media_helper.py"
        script.write_text(FAKE_HELPER, encoding="utf-8")
        if os.name == "nt":
            self.path = directory / "localsr-media.cmd"
            self.path.write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8")
        else:
            self.path = directory / "localsr-media"
            self.path.write_text(
                f"#!/bin/sh\nexec '{sys.executable}' '{script}' \"$@\"\n", encoding="utf-8"
            )
            self.path.chmod(0o755)

    def configure(self, **settings) -> None:
        settings.setdefault("platform", "Windows")
        settings.setdefault(
            "selftest", {"ok": True, "decoders": {"h264": True, "hevc": True, "aac": True}}
        )
        settings.setdefault("encoders", {"h264": True, "hevc": True})
        settings["log"] = str(self.log)
        self.config.write_text(json.dumps(settings), encoding="utf-8")
        self.log.write_text("", encoding="utf-8")

    def calls(self) -> list[list[str]]:
        return [json.loads(line) for line in self.log.read_text(encoding="utf-8").splitlines()]


@pytest.fixture
def fake(tmp_path, monkeypatch) -> FakeHelper:
    helper = FakeHelper(tmp_path)
    helper.configure()
    monkeypatch.setenv("FAKE_MEDIA_HELPER_CONFIG", str(helper.config))
    monkeypatch.setenv(system_codecs.ENVIRONMENT_VARIABLE, str(helper.path))
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setattr(media_bridge, "implicit_user_ffmpeg", lambda: None)
    return helper


def detect() -> SystemCodecs | None:
    return system_codecs.detect_system_codecs(refresh=True)


def test_a_windows_helper_counts_only_after_its_self_test_passes(fake, monkeypatch, tmp_path):
    found = detect()
    assert found is not None and found.label == "Windows"
    assert ["selftest"] in fake.calls()

    fake.configure(selftest={"ok": False, "reason": "Media Foundation is not installed"})
    assert detect() is None

    # A helper without the self-test (the 0.8.0 prototype) answers "unknown command".
    fake.configure()
    config = json.loads(fake.config.read_text(encoding="utf-8"))
    del config["selftest"]
    fake.config.write_text(json.dumps(config), encoding="utf-8")
    assert detect() is None

    monkeypatch.setenv(system_codecs.ENVIRONMENT_VARIABLE, str(tmp_path / "missing.exe"))
    assert detect() is None
    assert media_bridge.media_capabilities()["system_codecs"] is None


def test_the_macos_helper_needs_no_self_test(fake, monkeypatch):
    monkeypatch.setattr(sys, "platform", "darwin")
    fake.configure(platform="macOS")
    found = detect()
    assert found is not None and found.label == "macOS"
    assert fake.calls() == [["version"]]


def test_windows_reports_only_the_encoders_it_has(fake):
    fake.configure(
        encoders={"h264": True, "hevc": False},
        selftest={"ok": True, "decoders": {"h264": True, "hevc": False, "aac": True}},
    )
    win = detect()
    assert win is not None
    assert win.can_encode("h264") is True
    assert win.can_encode("hevc") is False
    assert win.encoder_for("h264", container="mp4") == "h264_mf"
    with pytest.raises(SystemCodecsError, match="HEVC Video Extensions"):
        win.encoder_for("hevc", container="mp4")
    report = media_bridge.media_capabilities()["system_codecs"]
    assert report["label"] == "Windows"
    assert report["encode"] == ["h264", "aac"]
    assert report["decode"] == ["h264", "aac"]
    assert report["containers"] == ["mp4"]
    # Without an HEVC encoder Automatic takes Windows' H.264 encoder, which it can decode.
    assert automatic_video_codec(MediaBridge(system=win), "mp4", "") == "h264"

    fake.configure(encoders={"h264": True, "hevc": True})
    system_codecs._encode_probe.clear()
    assert win.encoder_for("hevc", container="mp4") == "hevc_mf"
    # An HEVC encoder without an HEVC decoder (no HEVC Video Extensions): Automatic writes
    # H.264, which this PC, LocalSR's preview and WebView2 can all play (lane 464, P5c-1).
    assert automatic_video_codec(MediaBridge(system=win), "mp4", "") == "h264"


@pytest.mark.parametrize(
    "encoders,decoders,expected",
    [
        # The laptop of lane 464: Intel's HEVC encoder MFT, no HEVC Video Extensions.
        ({"h264": True, "hevc": True}, {"h264": True, "hevc": False, "aac": True}, "h264"),
        ({"h264": True, "hevc": True}, {"h264": True, "hevc": True, "aac": True}, "hevc"),
        ({"h264": False, "hevc": True}, {"h264": True, "hevc": False, "aac": True}, "av1"),
        ({"h264": True, "hevc": True}, {"h264": False, "hevc": False, "aac": True}, "av1"),
    ],
)
def test_windows_automatic_picks_only_a_codec_windows_can_also_decode(
    fake, encoders, decoders, expected
):
    fake.configure(encoders=encoders, selftest={"ok": True, "decoders": decoders})
    system_codecs._encode_probe.clear()
    win = detect()
    assert win is not None
    assert automatic_video_codec(MediaBridge(system=win), "mp4", "") == expected
    # MOV is not a Windows system container; Automatic keeps its HEVC-for-MOV rule.
    assert automatic_video_codec(MediaBridge(system=win), "mov", "") == "hevc"


def test_macos_automatic_still_picks_the_hardware_hevc_encoder(monkeypatch):
    mac = SystemCodecs("/fake/localsr-media", 2, "macOS", decoders=("h264", "aac"))
    monkeypatch.setattr(SystemCodecs, "can_encode", lambda *_args, **_kwargs: True)
    assert automatic_video_codec(MediaBridge(system=mac), "mp4", "") == "hevc"
    assert automatic_video_codec(MediaBridge(system=mac), "mov", "") == "hevc"
    assert automatic_video_codec(MediaBridge(system=mac), "mp4", "preserve") == "av1"


def test_windows_without_hevc_hands_the_export_to_the_users_ffmpeg(fake):
    fake.configure(encoders={"h264": True, "hevc": False})
    win = detect()

    class UserFFmpeg:
        path = "C:/ffmpeg/bin/ffmpeg.exe"
        version = "8"

        def encoder_for(self, codec, *, hdr=False, **_):
            return "libx265"

    user = UserFFmpeg()
    both = MediaBridge(system=win, user=user)  # type: ignore[arg-type]
    assert both.export_provider("h264", container="mp4") is win
    assert both.export_provider("hevc", container="mp4") is user
    alone = MediaBridge(system=win)
    with pytest.raises(ExternalFFmpegError, match="HEVC Video Extensions"):
        alone.export_provider("hevc", container="mp4")
    with pytest.raises(ValueError, match="HEVC Video Extensions"):
        media_bridge.validate_export(alone, "hevc", "mp4", size=(1920, 1080))


def test_windows_writes_mp4_only(fake):
    win = detect()
    with pytest.raises(SystemCodecsError, match="MP4"):
        win.encoder_for("hevc", container="mov")
    with pytest.raises(SystemCodecsError, match="MP4"):
        win.encoder_for("h264", container="mkv")
    with pytest.raises(SystemCodecsError, match="ProRes"):
        win.encoder_for("prores", container="mov")


def test_windows_hdr_and_ten_bit_need_a_main10_encoder(fake):
    fake.configure(main10=False)
    win = detect()
    with pytest.raises(SystemCodecsError, match="Main 10"):
        win.encoder_for("hevc", hdr=True, container="mp4")
    with pytest.raises(SystemCodecsError, match="Main 10"):
        win.encoder_for("hevc", container="mp4", video_bit_depth=10)
    assert any("--hdr" in call for call in fake.calls())

    fake.configure(main10=True)
    system_codecs._encode_probe.clear()
    assert win.encoder_for("hevc", hdr=True, container="mp4") == "hevc_mf"
    assert win.encoder_for("hevc", container="mp4", video_bit_depth=10) == "hevc_mf"


def test_windows_asks_about_the_export_size(fake):
    fake.configure(max_pixels=4096 * 2304)
    win = detect()
    alone = MediaBridge(system=win)
    assert alone.export_provider("h264", container="mp4", size=(3840, 2160)) is win
    with pytest.raises(ExternalFFmpegError, match="7680x4320"):
        alone.export_provider("h264", container="mp4", size=(7680, 4320))
    sizes = [call for call in fake.calls() if call[:1] == ["canencode"] and "7680" in call]
    assert sizes, fake.calls()


def tone(path: Path, rate: int, seconds: float = 0.5) -> Path:
    samples = (np.sin(np.arange(int(rate * seconds)) / rate * 2 * np.pi * 440) * 0.3).astype(
        np.float32
    )
    with av.open(str(path), "w", format="matroska") as container:
        stream = container.add_stream("flac", rate=rate)
        stream.codec_context.layout = "mono"
        frame = av.AudioFrame.from_ndarray(samples[None, :], format="flt", layout="mono")
        frame.sample_rate = rate
        frame.pts = 0
        for packet in stream.encode(frame):
            container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def test_windows_aac_gets_44_1_or_48_khz_audio(fake, tmp_path):
    fake.configure(aac_rates=[44100, 48000])
    win = detect()
    assert win.can_encode_audio(32000, 1) is True
    asked = [call for call in fake.calls() if "--audio-rate" in call]
    assert asked and asked[-1][asked[-1].index("--audio-rate") + 1] == "48000"
    assert win.can_encode_audio(44100, 2) is True

    source = tone(tmp_path / "tone32k.mkv", 32000)
    wavs = win.source_audio(source, tmp_path / "win.wav", None)
    with wave.open(str(wavs), "rb") as decoded:
        assert decoded.getframerate() == 48000
    # macOS keeps the source's rate (its AAC encoder takes 32 kHz).
    mac = SystemCodecs("/fake-mac", 2)
    kept = mac.source_audio(source, tmp_path / "mac.wav", None)
    with wave.open(str(kept), "rb") as decoded:
        assert decoded.getframerate() == 32000


@pytest.mark.parametrize(
    ("label", "version", "muxes"),
    [
        ("Windows", 2, False),
        ("Windows", 3, True),
        ("macOS", 3, False),
        ("macOS", 4, True),
    ],
)
def test_the_helper_adds_a_soundtrack_after_the_picture_from_its_mux_version(label, version, muxes):
    """Lane 394's ``mux`` is in the macOS helper from version 4 and in the Windows helper
    from version 3; an older helper keeps the master route for sound."""
    assert SystemCodecs("/fake/localsr-media", version, label).muxes_soundtracks is muxes


@pytest.mark.parametrize(("version", "streams"), [(2, False), (3, True)])
def test_a_windows_trim_with_sound_streams_its_pictures_with_a_mux_capable_helper(
    fake, tmp_path, version, streams
):
    """The engine's choice (video_io._streams_to_system_pictures) is the macOS one: a
    trimmed H.264 export with sound skips the FFV1 master once the helper can mux."""
    from localsr.core.video_io import _streams_to_system_pictures

    fake.configure(version=version)
    win = detect()
    assert win is not None and win.version == version
    source = tone(tmp_path / "sound.mkv", 48000)
    assert (
        _streams_to_system_pictures(
            MediaBridge(system=win), "h264", "mp4", "", 8, 128, 96, audio_source=str(source), fps=25
        )
        is streams
    )
    assert _streams_to_system_pictures(
        MediaBridge(system=win), "h264", "mp4", "", 8, 128, 96, audio_source=None, fps=25
    )


def test_a_windows_helper_with_mux_probes_whether_late_light_can_be_written(fake):
    """SDR-to-PQ light levels measured while rendering (lane 394 case 1): the Windows
    helper takes the same placeholder probe as the Mac's. This fake writes no file, so
    the answer is no and the export keeps the master route; version 2 is not asked."""
    fake.configure(version=2, main10=True)
    assert detect().content_light_finalizable() is False
    assert not [call for call in fake.calls() if call[:1] == ["encode"]]

    fake.configure(version=3, main10=True)
    win = detect()
    assert win.content_light_finalizable() is False
    probes = [call for call in fake.calls() if call[:1] == ["encode"]]
    assert len(probes) == 1
    probe = probes[0]
    assert probe[probe.index("--codec") + 1] == "hevc"
    assert probe[probe.index("--hdr") + 1] == "PQ"
    assert probe[probe.index("--content-light") + 1] == "ffffffff"
    # Cached for the helper and process.
    assert win.content_light_finalizable() is False
    assert len([call for call in fake.calls() if call[:1] == ["encode"]]) == 1


def mingw() -> str | None:
    return shutil.which("x86_64-w64-mingw32-g++")


def test_windows_url_sink_uses_standard_mp4_finalization():
    # The URL-only sink writer may open its output write-only. Moving moov before
    # mdat requires rereading the file during Finalize and failed with E_ACCESSDENIED
    # on Windows CI. Guard the native configuration even on hosts without MF.
    source = (ROOT / "packaging/windows/media-helper/src/main.cpp").read_text(encoding="utf-8")
    assert not re.search(
        r"SetUINT32\(\s*(?:kMoovBeforeMdat|MF_MPEG4SINK_MOOV_BEFORE_MDAT)\s*,\s*(?:TRUE|true|1)\s*\)",
        source,
    )


def test_windows_h264_colour_survives_mp4_finalization():
    source = (ROOT / "packaging/windows/media-helper/src/main.cpp").read_text(encoding="utf-8")
    encoder = source.split("class Encoder {", 1)[1].split(
        "std::unique_ptr<Encoder> open_encoder", 1
    )[0]
    # Both the encoder's compressed and uncompressed media types carry the colour
    # attributes. The MPEG-4 sink can omit them from its sample description.
    assert "apply_color(output.Get(), settings.color, settings.hdr)" in encoder
    assert "apply_color(input.Get(), settings.color, settings.hdr)" in encoder
    for value, attribute in (
        ("MFVideoPrimaries_BT709", "MF_MT_VIDEO_PRIMARIES"),
        ("MFVideoTransFunc_709", "MF_MT_TRANSFER_FUNCTION"),
        ("MFVideoTransferMatrix_BT709", "MF_MT_YUV_MATRIX"),
    ):
        assert f'{{"bt709", {value}}}' in source
        assert f"type->SetUINT32({attribute}," in source
    finish = encoder.split("void finish()", 1)[1].split("private:", 1)[0]
    assert finish.index("writer_->Finalize()") < finish.index("writer_.Reset()")
    assert "write_mp4_metadata" in finish
    assert finish.index("writer_.Reset()") < finish.index("write_mp4_metadata")
    assert "set_mp4_bt709(movie, *bt709)" in source
    assert "GetAllocatedBlob(MF_MT_MPEG4_SAMPLE_DESCRIPTION" in source


def test_windows_mp4_audio_order_uses_track_identifiers():
    source = (ROOT / "packaging/windows/media-helper/src/main.cpp").read_text(encoding="utf-8")
    inspect = source.split("AssetInfo inspect(", 1)[1].split("// MARK: - WAV files", 1)[0]
    # Keep MP4 track order independent of the source reader's enumeration.
    assert "GetStreamIdentifier" in source
    assert "order_mp4_audio(movie, audio_ids)" in source
    assert "GetIdentifier(&id)" in source
    assert "order_audio_by_mp4_tracks(path, info.audio)" in inspect
    assert "track_id" in inspect


# The Windows DLLs localsr-media.exe may import directly. Media Foundation itself is
# loaded at run time, so a PC without it (Windows N without the Media Feature Pack,
# Windows Server without Server Media Foundation) can still start the helper, which
# then fails its self-test instead of the loader showing a missing-DLL dialog.
OS_IMPORTS = {
    "kernel32.dll",
    "ole32.dll",
    "oleaut32.dll",
    "d3d11.dll",
    "dxgi.dll",
    "user32.dll",
    "advapi32.dll",
    "msvcrt.dll",
    "shell32.dll",
}


def test_windows_helper_cross_builds_with_mingw_without_warnings(tmp_path):
    if mingw() is None:
        pytest.skip("mingw-w64 (x86_64-w64-mingw32-g++) is not installed")
    sys.path.insert(0, str(ROOT / "scripts"))
    import build_windows_media_helper as builder

    output = tmp_path / "localsr-media.exe"
    log: list[str] = []
    builder.build(output, toolchain="mingw", force=True, build_dir=tmp_path / "build", log=log)
    assert output.is_file() and output.read_bytes()[:2] == b"MZ"
    warnings_found = [line for line in log if re.search(r"warning", line, re.I)]
    assert warnings_found == []
    objdump = shutil.which("x86_64-w64-mingw32-objdump")
    if objdump is not None:
        dump = subprocess.run(
            [objdump, "-p", str(output)], capture_output=True, text=True, check=True
        ).stdout
        imported = {match.lower() for match in re.findall(r"DLL Name: (\S+)", dump, flags=re.I)}
        crt = {name for name in imported if name.startswith("api-ms-win-crt-")}
        assert imported - crt <= OS_IMPORTS, imported
        assert "mfplat.dll" not in imported and "mfreadwrite.dll" not in imported


def test_windows_helper_ships_beside_the_windows_worker():
    preview = (ROOT / "scripts" / "build_tauri_preview.py").read_text(encoding="utf-8")
    assert "build_windows_media_helper" in preview
    binaries = json.loads((ROOT / "packaging/third-party/binaries.json").read_text("utf-8"))
    entries = [item for item in binaries["entries"] if item["glob"] == "engine/localsr-media.exe"]
    assert entries and entries[0]["platforms"] == ["windows"]
    sys.path.insert(0, str(ROOT / "scripts"))
    from verify_shipped_binaries import normalize_relpath

    assert normalize_relpath("localsr-media.exe") == "engine/localsr-media.exe"
    workflow = (ROOT / ".github/workflows/windows-installers.yml").read_text(encoding="utf-8")
    assert "test_windows_media_helper_protocol.py" in workflow


class _MuxRecordingSystem(SystemCodecs):
    """A ``SystemCodecs`` double that writes real MP4/MOV video and records ``mux_soundtracks``."""

    def __init__(
        self,
        *,
        version: int = 3,
        label: str = "Windows",
        aac_channels: set[int] | None = None,
    ) -> None:
        super().__init__("/fake/localsr-media", version, label)
        object.__setattr__(
            self,
            "_aac_channels",
            {1, 2} if aac_channels is None else set(aac_channels),
        )
        object.__setattr__(self, "encode_calls", [])
        object.__setattr__(self, "mux_calls", [])

    def can_encode(self, video_codec: str, *_args, **_kwargs) -> bool:
        return video_codec in {"h264", "hevc"}

    def can_encode_audio(self, sample_rate: int, channels: int = 2) -> bool:
        return int(channels) in self._aac_channels

    def encoder_for(self, video_codec: str, *, container: str = "mp4", **_kwargs) -> str:
        if video_codec not in {"h264", "hevc"}:
            raise SystemCodecsError(f"unsupported codec {video_codec}")
        if self.label == "Windows" and container != "mp4":
            raise SystemCodecsError("Windows system codecs write MP4 only.")
        return "h264_mf" if video_codec == "h264" else "hevc_mf"

    def encode_frames(
        self,
        frames,
        destination: Path,
        *,
        video_codec: str,
        container: str,
        audio=None,
        **_kwargs,
    ) -> int:
        import io
        from fractions import Fraction

        from localsr.core.media_codecs import add_parameter_copy

        items = list(frames)
        self.encode_calls.append({"audio": audio, "frames": len(items), "container": container})
        fmt = "mov" if container == "mov" else "mp4"
        width = items[0].rgb.shape[1]
        height = items[0].rgb.shape[0]
        origin = items[0].timestamp
        if container == "mov":
            header = f"YUV4MPEG2 W{width} H{height} F10:1 Ip A1:1 C420\n".encode()
            with (
                av.open(io.BytesIO(header), format="yuv4mpegpipe") as tpl,
                av.open(str(destination), mode="w", format=fmt) as out,
            ):
                stream = add_parameter_copy(out, tpl.streams.video[0])
                stream.time_base = Fraction(1, 10)
                payload = bytes(width * height * 3 // 2)
                for item in items:
                    pkt = av.Packet(payload)
                    pkt.stream = stream
                    pkt.pts = pkt.dts = int(round((item.timestamp - origin) * 10))
                    pkt.duration = 1
                    pkt.time_base = Fraction(1, 10)
                    pkt.is_keyframe = True
                    out.mux(pkt)
            return len(items)
        with av.open(str(destination), mode="w", format=fmt) as out:
            stream = out.add_stream("libvpx-vp9", rate=10)
            stream.width = width
            stream.height = height
            stream.pix_fmt = "yuv420p"
            stream.options = {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0"}
            for item in items:
                vf = av.VideoFrame.from_ndarray(item.rgb, format="rgb24")
                vf.pts = int(round((item.timestamp - origin) * 10))
                vf.time_base = Fraction(1, 10)
                for pkt in stream.encode(vf):
                    out.mux(pkt)
            for pkt in stream.encode():
                out.mux(pkt)
        return len(items)

    def mux_soundtracks(
        self,
        video: Path,
        audio,
        destination: Path,
        *,
        container: str,
        cancel_event=None,
    ) -> None:
        from localsr.core.media_codecs import add_copied_stream, encoder_available

        specs = []
        for item in audio:
            with wave.open(str(item), "rb") as wav:
                specs.append(
                    {
                        "rate": wav.getframerate(),
                        "channels": wav.getnchannels(),
                        "seconds": wav.getnframes() / wav.getframerate(),
                    }
                )
        self.mux_calls.append({"container": container, "tracks": specs})
        audio_codec = "aac" if encoder_available("aac") else "libopus"
        fmt = "mov" if container == "mov" else "mp4"
        with (
            av.open(str(video), options={"protocol_whitelist": "file"}) as src,
            av.open(str(destination), mode="w", format=fmt) as out,
        ):
            v_in = src.streams.video[0]
            v_out = add_copied_stream(out, v_in)
            a_outs = []
            for item, spec in zip(audio, specs, strict=True):
                rate = spec["rate"] if audio_codec == "aac" else 48000
                layout = "mono" if spec["channels"] == 1 else "stereo"
                a_out = out.add_stream(audio_codec, rate=rate)
                a_out.layout = layout
                a_out.format = "fltp" if audio_codec == "aac" else "flt"
                a_outs.append((item, a_out))
            for pkt in src.demux(v_in):
                if pkt.dts is None and pkt.pts is None:
                    continue
                pkt.stream = v_out
                out.mux(pkt)
            for item, a_out in a_outs:
                with av.open(str(item), options={"protocol_whitelist": "file"}) as w_in:
                    resampler = av.AudioResampler(
                        format=a_out.format.name,
                        layout=a_out.layout.name,
                        rate=a_out.rate,
                    )
                    for frame in w_in.decode(audio=0):
                        for resampled in resampler.resample(frame):
                            for pkt in a_out.encode(resampled):
                                out.mux(pkt)
                    for resampled in resampler.resample(None):
                        for pkt in a_out.encode(resampled):
                            out.mux(pkt)
                    for pkt in a_out.encode():
                        out.mux(pkt)


def _timed_frames(count: int = 10, *, fps: int = 10, start_index: int = 0):
    from fractions import Fraction

    from localsr.core.video_io import TimedVideoFrame

    rgb = np.full((64, 64, 3), 90, dtype=np.uint8)
    return [
        TimedVideoFrame(
            i,
            rgb,
            Fraction(start_index + i, fps),
            Fraction(1, fps),
            Fraction(1, fps),
        )
        for i in range(count)
    ]


def _flac_mkv(
    path: Path,
    *,
    tracks: tuple[tuple[int, str, str | None], ...] = ((44100, "mono", "eng"),),
    seconds: float = 1.0,
) -> Path:
    with av.open(str(path), "w", format="matroska") as container:
        streams = []
        for rate, layout, language in tracks:
            stream = container.add_stream("flac", rate=rate)
            stream.codec_context.layout = layout
            if language:
                stream.metadata["language"] = language
            streams.append((stream, rate, layout))
        for stream, rate, layout in streams:
            channels = len(av.AudioLayout(layout).channels)
            total = int(rate * seconds)
            t = np.arange(total, dtype=np.float32) / rate
            tone_data = (np.sin(2 * np.pi * 440.0 * t) * 12000).astype(np.int16)
            samples = np.tile(tone_data, (channels, 1))
            for offset in range(0, total, 4096):
                chunk = samples[:, offset : offset + 4096]
                frame = av.AudioFrame.from_ndarray(chunk, format="s16p", layout=layout)
                frame.sample_rate = rate
                frame.pts = offset
                from fractions import Fraction

                frame.time_base = Fraction(1, rate)
                for pkt in stream.encode(frame):
                    container.mux(pkt)
            for pkt in stream.encode():
                container.mux(pkt)
    return path


def _srt_mkv(path: Path) -> Path:
    from fractions import Fraction

    with av.open(str(path), "w", format="matroska") as out:
        v_stream = out.add_stream("libvpx-vp9", rate=10)
        v_stream.width = v_stream.height = 64
        v_stream.pix_fmt = "yuv420p"
        v_stream.options = {"deadline": "realtime", "cpu-used": "8", "lag-in-frames": "0"}
        s_out = out.add_mux_stream("subrip", time_base=Fraction(1, 1000))
        s_out.metadata["language"] = "eng"
        for idx in range(10):
            vf = av.VideoFrame.from_ndarray(
                np.full((64, 64, 3), 40, dtype=np.uint8), format="rgb24"
            )
            vf.pts = idx
            for pkt in v_stream.encode(vf):
                out.mux(pkt)
        for pkt in v_stream.encode():
            out.mux(pkt)
        for start_ms, dur_ms, text in ((0, 400, b"First line"), (500, 400, b"Second line")):
            pkt = av.Packet(text)
            pkt.stream = s_out
            pkt.pts = pkt.dts = start_ms
            pkt.duration = dur_ms
            pkt.time_base = Fraction(1, 1000)
            out.mux(pkt)
    return path


def test_whole_clip_windows_stream_export_with_keep_partial_muxes_aac_via_helper(tmp_path):
    """WP-24 / PA-19: a whole-clip Windows system-codec MP4 export with worker keep_partial
    must route FLAC sound (from system-decoded H.264/HEVC inputs) through localsr-media's
    AAC mux instead of remuxing raw FLAC into MP4 via PyAV."""
    import threading

    from localsr.core.media_codecs import encoder_available
    from localsr.core.video_io import encode_video

    source = _flac_mkv(tmp_path / "source.mkv", tracks=[(44100, "mono", "fra")], seconds=1.0)
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    output = tmp_path / "out.mp4"

    written = encode_video(
        iter(_timed_frames(10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
    )

    assert written == str(output)
    # Picture encode stays audio-free while keep_partial is enabled so stops remain safe.
    assert system.encode_calls == [{"audio": None, "frames": 10, "container": "mp4"}]
    assert len(system.mux_calls) == 1
    assert system.mux_calls[0]["container"] == "mp4"
    assert len(system.mux_calls[0]["tracks"]) == 1
    assert system.mux_calls[0]["tracks"][0]["rate"] == 44100
    assert system.mux_calls[0]["tracks"][0]["channels"] == 1

    expected_codec = "aac" if encoder_available("aac") else "opus"
    with av.open(str(output)) as result:
        assert len(result.streams.audio) == 1
        audio = result.streams.audio[0]
        assert audio.codec_context.name == expected_codec
        assert audio.codec_context.name != "flac"
        assert audio.metadata.get("language") == "fra"


def test_stopped_windows_stream_export_trims_wav_before_helper_mux(tmp_path):
    """When keep_partial stops mid-way, the helper mux receives only the kept picture's
    sound window rather than the whole source soundtrack."""
    import threading

    from localsr.core.video_io import encode_video

    source = _flac_mkv(tmp_path / "long_source.mkv", tracks=[(44100, "mono", "eng")], seconds=2.0)
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    frames = _timed_frames(10)

    def stopped_frames():
        yield from frames[:4]
        raise InterruptedError("stopped")

    written = encode_video(
        stopped_frames(),
        str(tmp_path / "out.mp4"),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: True,
        cancel_event=threading.Event(),
    )

    assert "_partial_" in written
    assert len(system.mux_calls) == 1
    assert system.mux_calls[0]["tracks"][0]["seconds"] == pytest.approx(0.4, abs=0.05)


def test_whole_clip_helper_mux_keeps_multitrack_subtitles_and_downmix_note(tmp_path):
    """Multi-track FLAC + separate SRT subtitles + 5.1 downmix note all survive helper
    soundtrack muxing without duplicating audio tracks or dropping captions."""
    import threading

    from localsr.core.media_codecs import encoder_available
    from localsr.core.video_io import encode_video

    cleaned = _flac_mkv(
        tmp_path / "cleaned.mkv",
        tracks=[(48000, "5.1", "eng"), (44100, "mono", "deu")],
        seconds=1.0,
    )
    subs = _srt_mkv(tmp_path / "subs.mkv")
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    notes: list[str] = []
    output = tmp_path / "out.mp4"

    encode_video(
        iter(_timed_frames(10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(cleaned),
        subtitle_source=str(subs),
        reencode_audio=True,
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
        note_callback=notes.append,
    )

    assert len(system.mux_calls) == 1
    assert [(t["rate"], t["channels"]) for t in system.mux_calls[0]["tracks"]] == [
        (48000, 2),
        (44100, 1),
    ]
    assert any("6-channel audio was mixed down to stereo" in note for note in notes)
    expected_codec = "aac" if encoder_available("aac") else "opus"
    with av.open(str(output)) as result:
        assert [s.codec_context.name for s in result.streams.audio] == [
            expected_codec,
            expected_codec,
        ]
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng", "deu"]
        assert len(result.streams.subtitles) == 1
        assert result.streams.subtitles[0].codec_context.name == "mov_text"
        assert result.streams.subtitles[0].metadata.get("language") == "eng"


@pytest.mark.parametrize(
    ("version", "aac_channels"),
    [(2, {1, 2}), (3, set())],
)
def test_whole_clip_stream_falls_back_when_helper_cannot_mux_aac(tmp_path, version, aac_channels):
    """Helpers without mux (Windows < 3) or without AAC support fall back to PyAV remux."""
    import threading

    from localsr.core.video_io import encode_video

    source = _flac_mkv(tmp_path / "source.mkv", tracks=[(44100, "mono", "eng")], seconds=1.0)
    system = _MuxRecordingSystem(version=version, label="Windows", aac_channels=aac_channels)
    output = tmp_path / "fallback.mp4"

    encode_video(
        iter(_timed_frames(10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
    )

    assert system.mux_calls == []
    with av.open(str(output)) as result:
        assert [s.codec_context.name for s in result.streams.audio] == ["flac"]


def test_whole_clip_stream_copies_native_compressed_audio_without_reencode(tmp_path, monkeypatch):
    """Already-native MP4/MOV compressed audio (AAC/AC-3/MP3/ALAC) and undecodable
    copyable tracks are copied unchanged rather than re-encoded through the helper."""
    import threading

    from localsr.core import media_codecs, video_io
    from localsr.core.media_codecs import encoder_available
    from localsr.core.video_io import encode_video

    if encoder_available("aac"):
        source = tmp_path / "native_audio.mp4"
        with av.open(str(source), "w", format="mp4") as container:
            stream = container.add_stream("aac", rate=48000)
            stream.codec_context.layout = "stereo"
            t = np.arange(48000, dtype=np.float32) / 48000
            tone_data = (np.sin(2 * np.pi * 440.0 * t) * 0.25).astype(np.float32)
            samples = np.stack([tone_data, tone_data])
            for offset in range(0, 48000, 1024):
                frame = av.AudioFrame.from_ndarray(
                    samples[:, offset : offset + 1024], format="fltp", layout="stereo"
                )
                frame.sample_rate = 48000
                frame.pts = offset
                for pkt in stream.encode(frame):
                    container.mux(pkt)
            for pkt in stream.encode():
                container.mux(pkt)

        system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
        output = tmp_path / "copied.mp4"
        encode_video(
            iter(_timed_frames(10)),
            str(output),
            fps=10.0,
            width=64,
            height=64,
            video_codec="h264",
            container_format="mp4",
            audio_source=str(source),
            external_ffmpeg=MediaBridge(system=system),
            stream_to_system=True,
            keep_partial=lambda: False,
            cancel_event=threading.Event(),
        )
        assert system.mux_calls == []
        with av.open(str(output)) as result:
            assert [s.codec_context.name for s in result.streams.audio] == ["aac"]

    # On the shipped runtime (no AAC decoder), a copyable undecodable track also stays on
    # PyAV stream-copy instead of invoking the helper mux.
    source_flac = _flac_mkv(tmp_path / "undecodable_sim.mkv", tracks=[(44100, "mono", "eng")])
    real_decodable = media_codecs.stream_decodable
    monkeypatch.setattr(
        video_io,
        "stream_decodable",
        lambda s: False if s.type == "audio" else real_decodable(s),
    )
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    assert video_io._helper_muxes_stream_audio(source_flac, system, "mp4") is False


def test_discard_on_stop_wait_respects_keep_callback():
    """DiscardOnStop supports ``wait()`` for ``SystemCodecs._stop_on_cancel`` without
    raising AttributeError or busy-spinning when keep_partial is True."""
    import threading

    from localsr.core.output_publish import DiscardOnStop

    cancel = threading.Event()
    keep = True
    signal = DiscardOnStop(cancel, lambda: keep)

    assert signal.wait(0.01) is False
    cancel.set()
    # Keep-partial stop does not discard, so wait() returns False after sleeping briefly.
    assert signal.wait(0.01) is False
    # Discard stop returns True immediately.
    keep = False
    assert signal.wait(0.01) is True


# Deterministic silent 48 kHz frames so tests build AAC/AC-3/E-AC-3/PCM24 containers
# under the licensing-clean PyAV runtime without patent encoders or external FFmpeg.
_AAC_STEREO_EXTRADATA = bytes.fromhex("1190")
_AAC_STEREO_PRIMING = bytes.fromhex("de02004c61766336322e32382e31303300422008c11838")
_AAC_STEREO_FRAME = bytes.fromhex("211004608c1c")
_AC3_STEREO_FRAME = bytes.fromhex(
    "0b77ef070c4043e106f00108080821010104571f3e7cf9f3e7cf9f3e7cfbfe75"
    "7cf9f3e7cf9f3e7cf8ff9d5f3e7cf9f3e7cf9f3e32ff1ecd9b2000000000001e"
    "3bbbbbbbbbbb8000000000000000000000000d6b5ad680000000007777777777"
    "770000000000000000000000000c00000000000003c777777777777000000000"
    "0000000000000001ad6b5ad0000000000eeeeeeeeeeee0000000000000000000"
    "0000018000000000000078eeeeeeeeeeee00000000000000000000000035ad6b"
    "5a0000000001dddddddddddc000000000000000000000000300000000000000f"
    "1dddddddddddc0000000000000000000000006b5ad6b40000000003bbbbbbbbb"
    "bb8000000000000000000000000600000000000001e3bbbbbbbbbbb800000000"
    "0000000000000000d6b5ad680000000007777777777770000000000000000000"
    "000000c00000000000003c7777777777770000000000000000000000001ad6b5"
    "ad0000000000eeeeeeeeeeee00000000000000000000000000000000000052b6"
)
_AC3_51_FRAME = bytes.fromhex(
    "0b7768f31440ebf8403efe004202020840404108080821010104202020555e3e"
    "7cf9f3e7cf9f3e7cf9f7fceaf9f3e7cf9f3e7cf9f1ff3abe7cf9f3e7cf9f3e7c"
    "7fceaf9f3e7cf9f3e7cf9f1ff3abe7cf9f3e7cf9f3e7c7fceaf9f3e7cf9f3e7c"
    "f9f1ff3ae5fe289122448912240000000003c6db6db78f1e3c77777700000000"
    "0000000000078db6db6f1e3c78eeeeee0000000000000000000f1b6db6de3c78"
    "f1dddddc0000000000000000001e36db6dbc78f1e3bbbbb80000000000000000"
    "003c6db6db78f1e3c77777700000000000000000006ed83e00000000000000f1"
    "b6db6de3c78f1dddddc0000000000000000001e36db6dbc78f1e3bbbbb800000"
    "00000000000003c6db6db78f1e3c777777000000000000000000078db6db6f1e"
    "3c78eeeeee0000000000000000000f1b6db6de3c78f1dddddc00000000000000"
    "00001bb60f800000000000003c6db6db78f1e3c7777770000000000000000000"
    "78db6db6f1e3c78eeeeee0000000000000000000f1b6db6de3c78f1dddddc000"
    "0000000000000001e36db6dbc78f1e3bbbbb80000000000000000003c6db6db7"
    "8f1e3c77777700000000000000000006ed83e00000000000000f1b6db6de3c78"
    "f1dddddc0000000000000000001e36db6dbc78f1e3bbbbb80000000000000000"
    "003c6db6db78f1e3c777777000000000000000000078db6db6f1e3c78eeeeee0"
    "000000000000000000f1b6db6de3c78f1dddddc0000000000000000001bb60f8"
    "00000000000003c6db6db78f1e3c777777000000000000000000078db6db6f1e"
    "3c78eeeeee0000000000000000000f1b6db6de3c78f1dddddc00000000000000"
    "00001e36db6dbc78f1e3bbbbb80000000000000000003c6db6db78f1e3c77777"
    "700000000000000000006ed83e00000000000000f1b6db6de3c78f1dddddc000"
    "0000000000000001e36db6dbc78f1e3bbbbb80000000000000000003c6db6db7"
    "8f1e3c777777000000000000000000078db6db6f1e3c78eeeeee000000000000"
    "0000000f1b6db6de3c78f1dddddc0000000000000000001bb60000000000e4d6"
)
_EAC3_STEREO_FRAME = bytes.fromhex(
    "0b7700bf3487c00020000000470000040404010101018f9f3e7cf9f3e7cf9f3e"
    "7dff3abe7cf9f3e7cf9f3e7c7fceaf9f3e7cf9f3e7cf9f00000000000778f1e3"
    "c7777777770000000000000000000d6b5ad6b5ad6be7c000000003bc78f1e3bb"
    "bbbbbb800000000000000000000000000003bc78f1e3bbbbbbbb800000000000"
    "00000006b5ad6b5ad6b5f3e000000001de3c78f1ddddddddc000000000000000"
    "00000000000001de3c78f1ddddddddc00000000000000000035ad6b5ad6b5af9"
    "f000000000ef1e3c78eeeeeeeee00000000000000000000000000000ef1e3c78"
    "eeeeeeeee0000000000000000001ad6b5ad6b5ad7cf800000000778f1e3c7777"
    "7777700000000000000000000000000000778f1e3c7777777770000000000000"
    "000000d6b5ad6b5ad6be7c000000003bc78f1e3bbbbbbbb80000000000000000"
    "0000000000003bc78f1e3bbbbbbbb80000000000000000006b5ad6b5ad6b5f3e"
    "000000001de3c78f1ddddddddc00000000000000000000000000000000001aaf"
)
_MP4_AUDIO_FOURCC = {
    b"mp4a": "aac",
    b"ec-3": "eac3",
    b"ac-3": "ac3",
    b"Opus": "opus",
    b"fLaC": "flac",
    b"in24": "pcm_s24le",
    b"sowt": "pcm_s16le",
    b"twos": "pcm_s16be",
    b"alac": "alac",
}


def _ebml_vint(length: int) -> bytes:
    import struct

    if length < 0x7F:
        return bytes([0x80 | length])
    if length < 0x3FFF:
        return struct.pack(">H", 0x4000 | length)
    return struct.pack(">I", 0x20000000 | length)[1:]


def _ebml_elem(eid: bytes, payload: bytes) -> bytes:
    return eid + _ebml_vint(len(payload)) + payload


def _ebml_uint(value: int) -> bytes:
    return value.to_bytes(max(1, (value.bit_length() + 7) // 8), "big")


def _single_audio_ebml(
    codec_id: str,
    rate: int,
    channels: int,
    payload: bytes,
    *,
    extradata: bytes = b"",
    language: str | None = None,
) -> bytes:
    """Minimal one-frame Matroska stream used as a PyAV stream-parameter template."""
    import struct

    header = _ebml_elem(
        b"\x1a\x45\xdf\xa3",
        _ebml_elem(b"\x42\x82", b"matroska")
        + _ebml_elem(b"\x42\x87", b"\x04")
        + _ebml_elem(b"\x42\x85", b"\x02"),
    )
    info = _ebml_elem(b"\x15\x49\xa9\x66", _ebml_elem(b"\x2a\xd7\xb1", _ebml_uint(1_000_000)))
    audio = _ebml_elem(
        b"\xe1",
        _ebml_elem(b"\xb5", struct.pack(">f", float(rate)))
        + _ebml_elem(b"\x9f", _ebml_uint(channels)),
    )
    entry = (
        _ebml_elem(b"\xd7", b"\x01")
        + _ebml_elem(b"\x73\xc5", b"\x01")
        + _ebml_elem(b"\x83", b"\x02")
        + _ebml_elem(b"\x86", codec_id.encode())
        + audio
    )
    if extradata:
        entry += _ebml_elem(b"\x63\xa2", extradata)
    if language:
        entry += _ebml_elem(b"\x22\xb5\x9c", language.encode())
    tracks = _ebml_elem(b"\x16\x54\xae\x6b", _ebml_elem(b"\xae", entry))
    block = _ebml_elem(b"\xa3", b"\x81" + struct.pack(">h", 0) + b"\x80" + payload)
    cluster = _ebml_elem(b"\x1f\x43\xb6\x75", _ebml_elem(b"\xe7", b"\x00") + block)
    return header + _ebml_elem(b"\x18\x53\x80\x67", info + tracks + cluster)


def _audio_codec_names(path: Path) -> list[str]:
    """Audio track codec names in order, falling back to MP4/MOV stsd 4CC when undecodable."""
    from localsr.core.mp4_language import _boxes, _movie

    fourccs: list[bytes] = []
    found = _movie(path)
    if found is not None:
        _, movie = found
        for kind, _, payload, end in _boxes(movie, 0, len(movie)):
            if kind != b"moov":
                continue
            for trak, _, trak_payload, trak_end in _boxes(movie, payload, end):
                if trak != b"trak":
                    continue
                for mdia, _, mdia_payload, mdia_end in _boxes(movie, trak_payload, trak_end):
                    if mdia != b"mdia":
                        continue
                    handler = None
                    stsd_fourcc = None
                    for child, _, cp, ce in _boxes(movie, mdia_payload, mdia_end):
                        if child == b"hdlr":
                            handler = movie[cp + 8 : cp + 12]
                        elif child == b"minf":
                            for mc, _, mcp, mce in _boxes(movie, cp, ce):
                                if mc != b"stbl":
                                    continue
                                for sc, _, scp, _sce in _boxes(movie, mcp, mce):
                                    if sc == b"stsd":
                                        stsd_fourcc = movie[scp + 12 : scp + 16]
                    if handler == b"soun" and stsd_fourcc is not None:
                        fourccs.append(stsd_fourcc)
    names: list[str] = []
    with av.open(str(path)) as container:
        for idx, stream in enumerate(container.streams.audio):
            if stream.codec_context is not None:
                names.append(stream.codec_context.name)
            elif idx < len(fourccs) and fourccs[idx] in _MP4_AUDIO_FOURCC:
                names.append(_MP4_AUDIO_FOURCC[fourccs[idx]])
            else:
                names.append("unknown")
    return names


def _encoded_audio_container(
    path: Path,
    *,
    fmt: str,
    tracks: tuple[tuple[str, int, str, str | None, float, float], ...],
) -> Path:
    """Write an audio-only container with ``(codec, rate, layout, language, start_s, dur_s)``
    using only codecs/demuxers available in the licensing-clean PyAV runtime."""
    import io
    import struct
    from contextlib import ExitStack
    from fractions import Fraction

    from localsr.core.media_codecs import add_copied_stream

    with ExitStack() as stack, av.open(str(path), "w", format=fmt) as container:
        writers: list = []
        for codec, rate, layout, language, start_s, dur_s in tracks:
            channels = len(av.AudioLayout(layout).channels)
            if codec == "flac":
                stream = container.add_stream("flac", rate=rate)
                stream.codec_context.layout = layout
                if language:
                    stream.metadata["language"] = language
                writers.append(("flac", stream, rate, layout, start_s, dur_s))
            elif codec == "pcm_s24le":
                total = int(round(rate * dur_s))
                pcm = bytes(total * channels * 3)
                wav_bytes = (
                    b"RIFF"
                    + struct.pack("<I", 36 + len(pcm))
                    + b"WAVEfmt "
                    + struct.pack(
                        "<IHHIIHH",
                        16,
                        1,
                        channels,
                        rate,
                        rate * channels * 3,
                        channels * 3,
                        24,
                    )
                    + b"data"
                    + struct.pack("<I", len(pcm))
                    + pcm
                )
                src = stack.enter_context(av.open(io.BytesIO(wav_bytes), format="wav"))
                in_stream = src.streams.audio[0]
                out_stream = add_copied_stream(container, in_stream)
                if language:
                    out_stream.metadata["language"] = language
                writers.append(("copy", src, in_stream, out_stream, rate, start_s))
            elif codec == "ac3":
                frame_bytes = _AC3_51_FRAME if channels == 6 else _AC3_STEREO_FRAME
                count = max(1, int(round(dur_s * rate / 1536)))
                src = stack.enter_context(av.open(io.BytesIO(frame_bytes * count), format="ac3"))
                in_stream = src.streams.audio[0]
                out_stream = add_copied_stream(container, in_stream)
                out_stream.time_base = Fraction(1, rate)
                if language:
                    out_stream.metadata["language"] = language
                writers.append(
                    ("packets", out_stream, [frame_bytes] * count, rate, 1536, start_s, False)
                )
            elif codec in {"aac", "eac3"}:
                if codec == "aac":
                    frame_bytes = _AAC_STEREO_FRAME
                    frame_samples = 1024
                    tpl = _single_audio_ebml(
                        "A_AAC",
                        rate,
                        channels,
                        frame_bytes,
                        extradata=_AAC_STEREO_EXTRADATA,
                        language=language,
                    )
                else:
                    frame_bytes = _EAC3_STEREO_FRAME
                    frame_samples = 1536
                    tpl = _single_audio_ebml(
                        "A_EAC3", rate, channels, frame_bytes, language=language
                    )
                src = stack.enter_context(av.open(io.BytesIO(tpl), format="matroska"))
                in_stream = src.streams.audio[0]
                out_stream = add_copied_stream(container, in_stream)
                out_stream.time_base = Fraction(1, rate)
                if language:
                    out_stream.metadata["language"] = language
                count = max(1, int(dur_s * rate // frame_samples))
                payloads = (
                    [_AAC_STEREO_PRIMING, *([frame_bytes] * count)]
                    if codec == "aac" and fmt == "mp4"
                    else [frame_bytes] * count
                )
                writers.append(
                    (
                        "packets",
                        out_stream,
                        payloads,
                        rate,
                        frame_samples,
                        start_s,
                        codec == "aac" and fmt == "mp4",
                    )
                )
            else:
                raise ValueError(f"Unsupported synthetic audio codec: {codec}")

        for spec in writers:
            if spec[0] == "flac":
                _, stream, rate, layout, start_s, dur_s = spec
                channels = len(av.AudioLayout(layout).channels)
                total = int(round(rate * dur_s))
                start_pts = int(round(rate * start_s))
                t = np.arange(total, dtype=np.float32) / rate
                tone_data = np.sin(2 * np.pi * 440.0 * t) * 0.25
                arr = np.tile((tone_data * 12000).astype(np.int16), (channels, 1))
                for offset in range(0, total, 4096):
                    frame = av.AudioFrame.from_ndarray(
                        arr[:, offset : offset + 4096], format="s16p", layout=layout
                    )
                    frame.sample_rate = rate
                    frame.pts = start_pts + offset
                    frame.time_base = Fraction(1, rate)
                    for pkt in stream.encode(frame):
                        container.mux(pkt)
                for pkt in stream.encode():
                    container.mux(pkt)
            elif spec[0] == "copy":
                _, src, in_stream, out_stream, rate, start_s = spec
                offset = int(round(start_s * rate))
                for pkt in src.demux(in_stream):
                    if pkt.dts is None:
                        continue
                    pkt.stream = out_stream
                    if offset:
                        pkt.pts = (pkt.pts or 0) + offset
                        pkt.dts = (pkt.dts or 0) + offset
                    container.mux(pkt)
            else:
                _, out_stream, payloads, rate, frame_samples, start_s, has_priming = spec
                start_pts = int(round(start_s * rate)) - (frame_samples if has_priming else 0)
                for idx, payload in enumerate(payloads):
                    pkt = av.Packet(payload)
                    pkt.stream = out_stream
                    pkt.pts = pkt.dts = start_pts + idx * frame_samples
                    pkt.duration = frame_samples
                    pkt.time_base = Fraction(1, rate)
                    container.mux(pkt)
    return path


def _audio_packet_bytes(path: Path, index: int = 0) -> list[bytes]:
    with av.open(str(path)) as container:
        stream = container.streams.audio[index]
        return [bytes(pkt) for pkt in container.demux(stream) if pkt.dts is not None]


@pytest.mark.parametrize(
    ("container", "codec", "label", "version", "keep_partial"),
    [
        ("mp4", "eac3", "Windows", 3, False),
        ("mp4", "eac3", "Windows", 3, lambda: False),
        ("mp4", "aac", "Windows", 3, False),
        ("mov", "pcm_s24le", "macOS", 4, False),
        ("mov", "pcm_s24le", "macOS", 4, lambda: False),
    ],
)
def test_whole_clip_stream_copies_native_audio_consistently_with_and_without_keep_partial(
    tmp_path, container, codec, label, version, keep_partial
):
    """W2-S15 & W2-S12: native-player-copyable tracks (including E-AC-3, stereo AAC, and
    MOV PCM) travel unchanged via remux whether keep_partial is True or False, preserving
    priming packets on untrimmed MP4/MOV exports."""
    import threading

    from localsr.core.video_io import encode_video

    src_fmt = "mov" if container == "mov" else "mp4"
    source = _encoded_audio_container(
        tmp_path / f"native.{src_fmt}",
        fmt=src_fmt,
        tracks=((codec, 48000, "stereo", "eng", 0.0, 1.0),),
    )
    system = _MuxRecordingSystem(version=version, label=label, aac_channels={1, 2})
    output = tmp_path / f"out.{container}"

    encode_video(
        iter(_timed_frames(10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="hevc",
        container_format=container,
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=keep_partial,
        cancel_event=threading.Event(),
    )

    assert system.encode_calls == [{"audio": None, "frames": 10, "container": container}]
    assert system.mux_calls == []
    assert _audio_codec_names(output) == [codec]
    with av.open(str(output)) as result:
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng"]
    if codec == "aac":
        # Untrimmed AAC copy preserves priming packets at t < 0 (keep_priming=True).
        assert _audio_packet_bytes(output) == _audio_packet_bytes(source)


def test_helper_mux_keeps_surviving_track_language_when_earlier_track_has_no_samples(tmp_path):
    """W2-S05: when an earlier decodable track produces 0 samples in [origin, origin+dur],
    its language must not shift onto a later surviving track."""
    import threading

    from localsr.core.video_io import encode_video

    source = _encoded_audio_container(
        tmp_path / "offset_tracks.mkv",
        fmt="matroska",
        tracks=(
            ("flac", 48000, "mono", "eng", 0.0, 0.3),
            ("flac", 48000, "mono", "deu", 0.0, 1.5),
        ),
    )
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    output = tmp_path / "out.mp4"

    encode_video(
        iter(_timed_frames(5, fps=10, start_index=5)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
    )

    assert len(system.mux_calls) == 1
    assert len(system.mux_calls[0]["tracks"]) == 1
    with av.open(str(output)) as result:
        assert len(result.streams.audio) == 1
        assert result.streams.audio[0].metadata.get("language") == "deu"


def test_mixed_native_surround_and_flac_preserves_native_and_muxes_flac(tmp_path):
    """W2-S04: mixed 5.1 AC-3 + stereo FLAC in MP4 preserves 5.1 AC-3 unchanged (without
    downmixing or emitting a downmix note) while encoding only the FLAC track via helper."""
    import threading

    from localsr.core.media_codecs import encoder_available
    from localsr.core.video_io import encode_video

    source = _encoded_audio_container(
        tmp_path / "mixed_ac3_flac.mkv",
        fmt="matroska",
        tracks=(
            ("ac3", 48000, "5.1", "eng", 0.0, 1.0),
            ("flac", 48000, "stereo", "deu", 0.0, 1.0),
        ),
    )
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    notes: list[str] = []
    output = tmp_path / "mixed.mp4"

    encode_video(
        iter(_timed_frames(10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
        note_callback=notes.append,
    )

    assert len(system.mux_calls) == 1
    assert len(system.mux_calls[0]["tracks"]) == 1
    assert notes == []
    expected_helper_codec = "aac" if encoder_available("aac") else "opus"
    with av.open(str(output)) as result:
        assert [s.codec_context.name for s in result.streams.audio] == [
            "ac3",
            expected_helper_codec,
        ]
        assert result.streams.audio[0].codec_context.channels == 6
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng", "deu"]
    assert _audio_packet_bytes(output, 0) == _audio_packet_bytes(source, 0)


def test_mixed_undecodable_aac_and_flac_in_mp4_keeps_aac_and_converts_flac(tmp_path, monkeypatch):
    """W2-S13: on the shipped runtime (no AAC decoder), an undecodable AAC track alongside
    decodable FLAC must preserve AAC bit-exact and encode FLAC via helper (never raw FLAC)."""
    import threading

    from localsr.core import media_codecs, video_audio, video_io
    from localsr.core.media_codecs import encoder_available
    from localsr.core.video_io import encode_video

    source = _encoded_audio_container(
        tmp_path / "mixed_aac_flac.mp4",
        fmt="mp4",
        tracks=(
            ("aac", 48000, "stereo", "eng", 0.0, 1.0),
            ("flac", 48000, "stereo", "deu", 0.0, 1.0),
        ),
    )
    original_aac_packets = _audio_packet_bytes(source, 0)

    real_decodable = media_codecs.stream_decodable

    def shipped_decodable(stream) -> bool:
        return real_decodable(stream) and stream.codec_context.codec.canonical_name != "aac"

    for module in (media_codecs, video_audio, video_io, system_codecs):
        monkeypatch.setattr(module, "stream_decodable", shipped_decodable)

    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})
    output = tmp_path / "mixed_shipped.mp4"

    encode_video(
        iter(_timed_frames(10)),
        str(output),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
    )

    assert len(system.mux_calls) == 1
    assert len(system.mux_calls[0]["tracks"]) == 1
    expected_helper_codec = "aac" if encoder_available("aac") else "opus"
    assert _audio_codec_names(output) == ["aac", expected_helper_codec]
    with av.open(str(output)) as result:
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng", "deu"]
    assert _audio_packet_bytes(output, 0) == original_aac_packets


def test_mixed_native_and_flac_with_subtitles_and_empty_flac_window(tmp_path):
    """Mixed native + FLAC keeps subtitles with keep_partial=False and omits a FLAC track
    that produces zero samples in the clip window without leaking raw FLAC into MP4."""
    import threading

    from localsr.core.media_codecs import encoder_available
    from localsr.core.video_io import encode_video

    subs = _srt_mkv(tmp_path / "subs.mkv")
    source = _encoded_audio_container(
        tmp_path / "mixed_short_flac.mkv",
        fmt="matroska",
        tracks=(
            ("ac3", 48000, "stereo", "eng", 0.0, 1.5),
            ("flac", 48000, "mono", "deu", 0.0, 0.2),
        ),
    )
    system = _MuxRecordingSystem(version=3, label="Windows", aac_channels={1, 2})

    # Whole clip (0.0..1.0s) with keep_partial=False and separate SRT subtitles:
    # copies AC-3, muxes FLAC via helper, and preserves mov_text captions.
    out_full = tmp_path / "full.mp4"
    encode_video(
        iter(_timed_frames(10)),
        str(out_full),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        subtitle_source=str(subs),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=False,
        cancel_event=threading.Event(),
    )
    expected_helper_codec = "aac" if encoder_available("aac") else "opus"
    with av.open(str(out_full)) as result:
        assert [s.codec_context.name for s in result.streams.audio] == [
            "ac3",
            expected_helper_codec,
        ]
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng", "deu"]
        assert len(result.streams.subtitles) == 1
        assert result.streams.subtitles[0].codec_context.name == "mov_text"

    # Shifted clip (0.5..1.0s): Track 1 FLAC ends at 0.2s (0 samples in window), so only
    # native Track 0 AC-3 survives and raw FLAC is never copied into MP4.
    system.mux_calls.clear()
    out_offset = tmp_path / "offset.mp4"
    encode_video(
        iter(_timed_frames(5, fps=10, start_index=5)),
        str(out_offset),
        fps=10.0,
        width=64,
        height=64,
        video_codec="h264",
        container_format="mp4",
        audio_source=str(source),
        external_ffmpeg=MediaBridge(system=system),
        stream_to_system=True,
        keep_partial=lambda: False,
        cancel_event=threading.Event(),
    )
    assert system.mux_calls == []
    with av.open(str(out_offset)) as result:
        assert [s.codec_context.name for s in result.streams.audio] == ["ac3"]
        assert [s.metadata.get("language") for s in result.streams.audio] == ["eng"]
