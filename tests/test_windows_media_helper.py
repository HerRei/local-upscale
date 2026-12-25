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
