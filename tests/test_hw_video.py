"""Tests for royalty-free hardware video encode/decode, bounded overlap, FFmpeg build flags,
and Windows Media Foundation system-codec helper integration (156-hw-video)."""

from __future__ import annotations

import importlib.util
import sys
import threading
import time
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def test_hw_av1_crf_mapping_is_monotonic_and_uses_valid_rc_options():
    from localsr.core.hw_video import hw_av1_encode_options

    for encoder in ("av1_qsv", "av1_nvenc", "av1_amf", "av1_vaapi"):
        q_high = hw_av1_encode_options(encoder, crf=12)
        q_mid = hw_av1_encode_options(encoder, crf=18)
        q_low = hw_av1_encode_options(encoder, crf=30)

        if encoder == "av1_qsv":
            assert (
                int(q_high["global_quality"])
                < int(q_mid["global_quality"])
                < int(q_low["global_quality"])
            )
            assert 1 <= int(q_mid["global_quality"]) <= 51
            assert "preset" in q_mid
        elif encoder == "av1_nvenc":
            assert q_mid["rc"] == "vbr"
            assert q_mid["b"] == "0"
            assert int(q_high["cq"]) < int(q_mid["cq"]) < int(q_low["cq"])
            assert 1 <= int(q_mid["cq"]) <= 51
        elif encoder == "av1_amf":
            assert q_mid["rc"] == "cqp"
            assert int(q_high["qp_i"]) < int(q_mid["qp_i"]) < int(q_low["qp_i"])
            assert 1 <= int(q_mid["qp_i"]) <= 255
            assert q_mid["qp_i"] == q_mid["qp_p"]
        elif encoder == "av1_vaapi":
            # Arrow Lake test showed -qp is ignored by av1_vaapi; must use rc_mode + global_quality.
            assert "qp" not in q_mid
            assert q_mid["rc_mode"] in {"ICQ", "CQP"}
            assert (
                int(q_high["global_quality"])
                < int(q_mid["global_quality"])
                < int(q_low["global_quality"])
            )
            assert 1 <= int(q_mid["global_quality"]) <= 255


def test_candidate_hw_av1_ordering_prefers_separate_igpu_for_amd_compute():
    from localsr.core.hw_video import LinuxDrmDevice, candidate_hw_av1_encoders

    linux_dual = (
        LinuxDrmDevice(path="/dev/dri/renderD128", vendor="intel", vendor_id="0x8086"),
        LinuxDrmDevice(path="/dev/dri/renderD129", vendor="amd", vendor_id="0x1002"),
    )
    # Upscaling on AMD dGPU (ROCm) with Intel Quick Sync iGPU present: pick Intel first so AMD compute is untouched.
    rocm_candidates = candidate_hw_av1_encoders(
        compute_device="rocm:0", platform_name="linux", drm_devices=linux_dual
    )
    assert rocm_candidates[0].encoder == "av1_qsv"
    assert rocm_candidates[0].device == "/dev/dri/renderD128"
    assert any(
        c.encoder == "av1_vaapi" and c.device == "/dev/dri/renderD128" for c in rocm_candidates
    )
    assert any(
        c.encoder == "av1_vaapi" and c.device == "/dev/dri/renderD129" for c in rocm_candidates
    )
    qsv_idx = next(i for i, c in enumerate(rocm_candidates) if c.encoder == "av1_qsv")
    amd_idx = next(
        i
        for i, c in enumerate(rocm_candidates)
        if c.encoder == "av1_vaapi" and c.device == "/dev/dri/renderD129"
    )
    assert qsv_idx < amd_idx

    # Windows with NVIDIA CUDA compute: NVENC first (fixed-function block), then Quick Sync, then AMF.
    win_cuda = candidate_hw_av1_encoders(compute_device="cuda:0", platform_name="win32")
    assert [c.encoder for c in win_cuda] == ["av1_nvenc", "av1_qsv", "av1_amf"]

    # Windows with AMD DirectML compute: Quick Sync first (separate chip if present), then AMD AMF.
    win_amd_dml = candidate_hw_av1_encoders(
        compute_device="dml:0", platform_name="win32", compute_vendor="amd"
    )
    assert [c.encoder for c in win_amd_dml[:2]] == ["av1_qsv", "av1_amf"]

    # macOS has no hardware AV1 encoder (VideoToolbox handles H.264/HEVC/ProRes via localsr-media).
    assert candidate_hw_av1_encoders(compute_device="mps", platform_name="darwin") == ()


def test_discover_linux_vaapi_devices_reads_sysfs_vendors(tmp_path):
    from localsr.core.hw_video import discover_linux_vaapi_devices

    drm = tmp_path / "drm"
    for name, vendor in [
        ("renderD128", "0x8086\n"),
        ("renderD129", "0x1002\n"),
        ("card0", "0x8086\n"),
    ]:
        dev = drm / name / "device"
        dev.mkdir(parents=True)
        (dev / "vendor").write_text(vendor)
    devices = discover_linux_vaapi_devices(sysfs_root=drm, dev_root=tmp_path / "dev_dri")
    assert [(d.path, d.vendor) for d in devices] == [
        (str(tmp_path / "dev_dri" / "renderD128"), "intel"),
        (str(tmp_path / "dev_dri" / "renderD129"), "amd"),
    ]


def test_probe_and_fallback_to_svt_av1(monkeypatch):
    from localsr.core import hw_video

    hw_video.clear_hw_probe_cache()

    # Default switch is OFF -> always libsvtav1, never probes hardware.
    monkeypatch.delenv(hw_video.HW_AV1_ENCODE_ENV, raising=False)
    probed: list[str] = []
    monkeypatch.setattr(
        hw_video, "_probe_encoder_frames", lambda cand, **kw: probed.append(cand.encoder) or True
    )
    spec = hw_video.resolve_av1_encode_spec(crf=18, compute_device="cuda:0", platform_name="win32")
    assert spec.encoder == "libsvtav1"
    assert probed == []

    # Opted in ("auto"): first candidate fails probe, second succeeds and is cached.
    monkeypatch.setenv(hw_video.HW_AV1_ENCODE_ENV, "auto")

    def fake_probe(cand, **kwargs):
        probed.append(cand.encoder)
        return cand.encoder == "av1_qsv"

    monkeypatch.setattr(hw_video, "_probe_encoder_frames", fake_probe)
    monkeypatch.setattr(
        hw_video, "encoder_available", lambda name: name in {"av1_nvenc", "av1_qsv", "libsvtav1"}
    )

    spec1 = hw_video.resolve_av1_encode_spec(crf=18, compute_device="cuda:0", platform_name="win32")
    assert spec1.encoder == "av1_qsv"
    assert spec1.pixel_format == "nv12"
    assert probed == ["av1_nvenc", "av1_qsv"]

    # Second call hits probe cache (no additional probe calls).
    spec2 = hw_video.resolve_av1_encode_spec(crf=22, compute_device="cuda:0", platform_name="win32")
    assert spec2.encoder == "av1_qsv"
    assert probed == ["av1_nvenc", "av1_qsv"]

    # Film grain requires SVT-AV1 synthesis -> falls back to libsvtav1 cleanly.
    spec_grain = hw_video.resolve_av1_encode_spec(
        crf=18, compute_device="cuda:0", platform_name="win32", av1_film_grain=15
    )
    assert spec_grain.encoder == "libsvtav1"

    # When all hardware probes fail -> automatic fallback to libsvtav1.
    hw_video.clear_hw_probe_cache()
    monkeypatch.setattr(hw_video, "_probe_encoder_frames", lambda cand, **kw: False)
    spec_fallback = hw_video.resolve_av1_encode_spec(
        crf=18, compute_device="cuda:0", platform_name="win32"
    )
    assert spec_fallback.encoder == "libsvtav1"


def test_should_prefer_hw_av1_gates_on_model_speed(monkeypatch):
    from localsr.core import hw_video

    # Off by default even for fast models.
    monkeypatch.delenv(hw_video.HW_AV1_ENCODE_ENV, raising=False)
    assert not hw_video.should_prefer_hw_av1(estimated_model_fps=25.0, sw_encode_fps=12.0)

    # In auto mode: fast model (SPAN / PULSE-S, 20 fps vs 12 fps SVT) prefers HW; slow model (SeedVR2, 0.05 fps) keeps SVT.
    monkeypatch.setenv(hw_video.HW_AV1_ENCODE_ENV, "auto")
    assert hw_video.should_prefer_hw_av1(estimated_model_fps=20.0, sw_encode_fps=12.0)
    assert not hw_video.should_prefer_hw_av1(estimated_model_fps=0.05, sw_encode_fps=12.0)
    # Explicit fast_export forces HW preference when switch is auto.
    assert hw_video.should_prefer_hw_av1(
        estimated_model_fps=0.05, sw_encode_fps=12.0, fast_export=True
    )


def test_hw_decode_is_off_by_default_and_royalty_free_only(monkeypatch):
    from localsr.core import hw_video

    monkeypatch.delenv(hw_video.HW_DECODE_ENV, raising=False)
    assert hw_video.selected_hw_decode_backend("av1", platform_name="linux") is None

    monkeypatch.setenv(hw_video.HW_DECODE_ENV, "auto")
    assert hw_video.selected_hw_decode_backend("av1", platform_name="linux") == "vaapi"
    assert hw_video.selected_hw_decode_backend("vp9", platform_name="win32") == "d3d11va"
    # Patent-licensed formats are never decoded by bundled FFmpeg hwaccel.
    assert hw_video.selected_hw_decode_backend("h264", platform_name="linux") is None
    assert hw_video.selected_hw_decode_backend("hevc", platform_name="win32") is None


def test_bounded_overlap_runs_producer_and_fake_encoder_concurrently():
    from localsr.core.hw_video import overlap_iterator

    produced: list[int] = []
    consumed: list[int] = []
    in_flight_max = 0
    in_flight = 0
    lock = threading.Lock()
    consumer_busy_with_0 = threading.Event()
    item0_consumer_done = threading.Event()
    item3_produced = threading.Event()
    producer_overlapped_with_0 = False
    consumer_saw_producer_ahead = False

    def slow_producer():
        nonlocal in_flight, in_flight_max, producer_overlapped_with_0
        for idx in range(6):
            if idx == 1:
                producer_overlapped_with_0 = (
                    consumer_busy_with_0.wait(timeout=5.0) and not item0_consumer_done.is_set()
                )
            with lock:
                in_flight += 1
                in_flight_max = max(in_flight_max, in_flight)
                produced.append(idx)
            if idx == 3:
                item3_produced.set()
            yield idx

    for item in overlap_iterator(slow_producer(), max_items=2):
        with lock:
            in_flight -= 1
        if item == 0:
            consumer_busy_with_0.set()
            consumer_saw_producer_ahead = item3_produced.wait(timeout=5.0)
            # While the encoder still holds item 0, the max_items=2 queue holds 1 and 2
            # and blocks the producer on item 3, so item 4 cannot be produced yet.
            with lock:
                assert 4 not in produced
            item0_consumer_done.set()
        consumed.append(item)

    assert consumed == [0, 1, 2, 3, 4, 5]
    assert producer_overlapped_with_0, "expected producer to run while encoder held item 0"
    assert consumer_saw_producer_ahead, (
        "expected producer to advance ahead while fake encoder was busy with item 0"
    )
    # Bounded queue never holds more than max_items + 1 active item.
    assert in_flight_max <= 3


def test_bounded_overlap_propagates_errors_and_cancellation():
    from localsr.core.hw_video import overlap_iterator

    def failing_producer():
        yield 0
        raise RuntimeError("fake model boom")

    with pytest.raises(RuntimeError, match="fake model boom"):
        list(overlap_iterator(failing_producer(), max_items=2))

    cancel = threading.Event()

    def infinite_producer():
        i = 0
        while True:
            yield i
            i += 1

    seen = []
    with pytest.raises(InterruptedError):
        for item in overlap_iterator(infinite_producer(), max_items=2, cancel_event=cancel):
            seen.append(item)
            if len(seen) == 3:
                cancel.set()


def test_bounded_overlap_stop_during_a_slow_frame_reports_the_cancel():
    # LOCALSR_VIDEO_ENCODE_QUEUE_DEPTH > 0 and a frame that takes over 5 s: Stop must
    # stay a cancel, not turn into "generator already executing".
    from localsr.core.hw_video import overlap_iterator

    inside = threading.Event()
    release = threading.Event()

    def slow_producer():
        yield 0
        inside.set()
        release.wait(30)
        yield 1

    cancel = threading.Event()
    frames = overlap_iterator(slow_producer(), max_items=2, cancel_event=cancel)
    try:
        assert next(frames) == 0
        assert inside.wait(5)
        cancel.set()
        with pytest.raises(InterruptedError):
            next(frames)
    finally:
        release.set()


def test_ffmpeg_hw_build_flags_stay_lgpl_and_royalty_free():
    media = _load_script(
        ROOT / "packaging" / "ffmpeg" / "build_lgpl_media.py", "_test_build_lgpl_hw"
    )
    policy = media.load_policy()

    # Default configure args remain unchanged (no HW codecs without opt-in).
    base_selected = {k: list(policy.get(k, [])) for k in media.COMPONENT_KINDS}
    base_args = media.ffmpeg_configure_args("/opt/prefix", base_selected, "Linux", arch="x86_64")
    assert not any("nvenc" in a or "vaapi" in a or "libvpl" in a or "amf" in a for a in base_args)

    # Opt-in hardware codec flags for Linux & Windows stay strictly LGPL + royalty-free.
    for system, arch in [("Linux", "x86_64"), ("Windows", "x86_64"), ("Windows", "aarch64")]:
        hw_args = media.hw_codec_configure_args(system, arch)
        media.check_forbidden_flags(hw_args, policy)
        joined = " ".join(hw_args)
        assert "--enable-gpl" not in joined
        assert "--enable-nonfree" not in joined
        assert "--enable-version3" not in joined
        assert "--enable-cuda-nvcc" not in joined
        for forbidden_codec in ("h264", "hevc", "aac", "videotoolbox", "mediafoundation", "prores"):
            assert forbidden_codec not in joined, (
                f"{forbidden_codec} leaked into {system}/{arch}: {hw_args}"
            )
        if arch == "x86_64":
            assert "av1_nvenc" in joined
            assert "av1_amf" in joined
            assert "av1_qsv" in joined
        if system == "Linux":
            assert "--enable-vaapi" in hw_args
            assert "av1_vaapi" in joined
        if system == "Windows":
            assert "--enable-d3d11va" in hw_args

    # Only royalty-free decode accelerators may be built into FFmpeg on Mac.
    mac = media.hw_codec_configure_args("Darwin", "arm64")
    assert "--enable-videotoolbox" in mac
    assert "--enable-hwaccel=av1_videotoolbox,vp9_videotoolbox,mpeg2_videotoolbox" in mac
    assert not any(codec in " ".join(mac) for codec in ("h264", "hevc", "prores", "aac"))
    args = media.ffmpeg_configure_args(
        "/opt/prefix", base_selected, "Darwin", extra=mac, arch="arm64"
    )
    assert "--disable-videotoolbox" not in args

    # External header licenses are all verified MIT.
    for key in ("nv-codec-headers", "amf", "libvpl"):
        assert key in media.HW_CODEC_SOURCES
        assert "MIT" in media.HW_CODEC_SOURCES[key]["license"]


def test_windows_system_codecs_support_and_skeleton_files(monkeypatch):
    from localsr.core import system_codecs

    win_helper = system_codecs.SystemCodecs(
        "C:/Program Files/LocalSR/localsr-media.exe", 2, label="Windows"
    )
    monkeypatch.setattr(
        system_codecs.SystemCodecs, "_run", lambda *a, **kw: {"h264": True, "hevc": True}
    )
    assert win_helper.name == "Windows system codecs"
    assert win_helper.encoder_for("h264", container="mp4") == "h264_mf"
    assert win_helper.encoder_for("hevc", container="mp4") == "hevc_mf"
    assert win_helper.encoder_for("hevc", hdr=True, container="mp4") == "hevc_mf"
    with pytest.raises(system_codecs.SystemCodecsError, match="ProRes"):
        win_helper.encoder_for("prores", container="mov")

    # Skeleton files and build script exist and target localsr-media/1.
    helper_dir = ROOT / "packaging" / "windows" / "media-helper"
    cmake = (helper_dir / "CMakeLists.txt").read_text(encoding="utf-8")
    cpp = (helper_dir / "src" / "main.cpp").read_text(encoding="utf-8")
    build_script = (ROOT / "scripts" / "build_windows_media_helper.py").read_text(encoding="utf-8")

    assert "mfplat" in cmake and "mfreadwrite" in cmake and "d3d11" in cmake
    assert "localsr-media/1" in cpp
    for cmd in ('"version"', '"probe"', '"decode"', '"encode"', '"canencode"'):
        assert cmd in cpp
    assert "_O_BINARY" in cpp
    assert "MF_READWRITE_ENABLE_HARDWARE_TRANSFORMS" in cpp
    assert "localsr-media.exe" in build_script


def test_encode_video_bounded_overlap_queue_preserves_frames(tmp_path):
    from localsr.core.video_io import TimedVideoFrame, decode_timed_frames, encode_video

    width, height, count = 64, 48, 5
    tb = Fraction(1, 24)
    expected = [np.full((height, width, 3), 30 + idx * 35, dtype=np.uint8) for idx in range(count)]

    def slow_frames():
        for idx, rgb in enumerate(expected):
            time.sleep(0.01)
            yield TimedVideoFrame(idx, rgb, Fraction(idx, 24), tb, tb)

    out = tmp_path / "overlapped.mkv"
    written = encode_video(
        slow_frames(),
        str(out),
        fps=24.0,
        container_format="mkv",
        video_codec="ffv1",
        width=width,
        height=height,
        encode_queue_depth=2,
    )
    assert Path(written).is_file()
    decoded = [f.rgb for f in decode_timed_frames(written)]
    assert len(decoded) == count
    for idx, (got, ref) in enumerate(zip(decoded, expected, strict=True)):
        assert abs(float(got.mean()) - float(ref.mean())) < 2.0, f"frame {idx} mean mismatch"


def test_resolve_av1_encode_spec_10bit_selects_p010le(monkeypatch):
    from localsr.core import hw_video

    hw_video.clear_hw_probe_cache()
    monkeypatch.setenv(hw_video.HW_AV1_ENCODE_ENV, "vaapi")
    monkeypatch.setattr(
        hw_video,
        "discover_linux_vaapi_devices",
        lambda **kw: (hw_video.LinuxDrmDevice("/dev/dri/renderD129", "amd", "0x1002"),),
    )
    monkeypatch.setattr(
        hw_video, "encoder_available", lambda name: name in {"av1_vaapi", "libsvtav1"}
    )
    seen_fmts: list[str] = []
    monkeypatch.setattr(
        hw_video,
        "_probe_encoder_frames",
        lambda cand, *, pixel_format="nv12", **kw: seen_fmts.append(pixel_format) or True,
    )
    spec = hw_video.resolve_av1_encode_spec(
        crf=18, video_bit_depth=10, compute_device="rocm:0", platform_name="linux"
    )
    assert spec.encoder == "av1_vaapi"
    assert spec.pixel_format == "p010le"
    assert seen_fmts == ["p010le"]
    assert "qp" not in spec.options
    assert spec.options["rc_mode"] in {"ICQ", "CQP"}


def test_av1_probe_checks_output_dimensions_and_keeps_selected_device(monkeypatch):
    from localsr.core import hw_video

    hw_video.clear_hw_probe_cache()
    monkeypatch.setenv(hw_video.HW_AV1_ENCODE_ENV, "vaapi")
    monkeypatch.setattr(
        hw_video,
        "discover_linux_vaapi_devices",
        lambda: (hw_video.LinuxDrmDevice("/dev/dri/renderD129", "amd", "0x1002"),),
    )
    monkeypatch.setattr(hw_video, "encoder_available", lambda name: True)
    probes = []

    def probe(candidate, **kwargs):
        probes.append((candidate.device, kwargs["width"], kwargs["height"]))
        return kwargs["width"] <= 3840

    monkeypatch.setattr(hw_video, "_probe_encoder_frames", probe)
    kwargs = {"compute_device": "rocm:0", "platform_name": "linux"}
    spec = hw_video.resolve_av1_encode_spec(width=3840, height=2160, **kwargs)
    assert spec.encoder == "av1_vaapi" and spec.device == "/dev/dri/renderD129"
    assert (
        hw_video.resolve_av1_encode_spec(width=7680, height=4320, **kwargs).encoder == "libsvtav1"
    )
    assert probes == [("/dev/dri/renderD129", 3840, 2160), ("/dev/dri/renderD129", 7680, 4320)]


def test_dav1d_name_is_recognized_as_av1_for_hardware_decode(monkeypatch):
    from localsr.core import hw_video

    monkeypatch.setenv(hw_video.HW_DECODE_ENV, "auto")
    assert hw_video.selected_hw_decode_backend("libdav1d", platform_name="linux") == "vaapi"


def test_hardware_decode_failure_reopens_cpu_and_preserves_frames(tmp_path, monkeypatch):
    from localsr.core import video_io

    source = tmp_path / "source.mkv"
    frames = [np.full((48, 64, 3), 20 + index * 30, np.uint8) for index in range(5)]
    video_io.encode_video(
        iter(frames),
        str(source),
        video_codec="ffv1",
        container_format="mkv",
        width=64,
        height=48,
        fps=24,
    )
    expected = list(video_io.decode_timed_frames(str(source)))
    # An unavailable device must be exercised at the real source-open/decode entry point.
    import av

    monkeypatch.setattr(
        video_io,
        "make_decode_hwaccel",
        lambda name: av.codec.hwaccel.HWAccel("cuda", device="99999"),
    )
    from localsr.core.media_route import collected_routes

    with collected_routes() as routes:
        actual = list(video_io.decode_timed_frames(str(source)))
    # The job's route line says the hardware decoder was given up (lane 475).
    assert routes["decode"].startswith("ffv1, software (hardware ffv1 failed: ")
    assert [frame.timestamp for frame in actual] == [frame.timestamp for frame in expected]
    assert len(actual) == len(expected)
    for got, want in zip(actual, expected, strict=True):
        np.testing.assert_array_equal(got.rgb, want.rgb)


def test_hw_av1_encoder_initialization_failure_uses_svt(tmp_path, monkeypatch):
    from localsr.core import video_io
    from localsr.core.media_codecs import VideoEncodeSpec

    monkeypatch.setattr(
        video_io, "resolve_av1_encode_spec", lambda **kw: VideoEncodeSpec("av1", "av1_qsv", "nv12")
    )
    monkeypatch.setattr(video_io, "require_bundled_encoder", lambda spec: None)

    def bad_device(*args, **kw):
        if args[0] == "av1_qsv":
            raise RuntimeError("device disappeared")

    monkeypatch.setattr(video_io, "make_encode_hwaccel", bad_device)
    path = tmp_path / "fallback.mp4"
    frames = [np.full((64, 64, 3), 50 + index * 10, np.uint8) for index in range(5)]
    from localsr.core.media_route import collected_routes

    with collected_routes() as routes:
        video_io.encode_video(
            iter(frames),
            str(path),
            video_codec="av1",
            width=64,
            height=64,
            fps=30,
        )
    assert routes["encode"] == "libsvtav1, software (hardware AV1 failed: device disappeared)"
    assert len(list(video_io.decode_timed_frames(str(path)))) == len(frames)


def test_intel_igpu_compute_prefers_qsv_and_falls_back_to_vaapi_then_svt(monkeypatch):
    from localsr.core import hw_video

    hw_video.clear_hw_probe_cache()
    intel_drm = (
        hw_video.LinuxDrmDevice(path="/dev/dri/renderD128", vendor="intel", vendor_id="0x8086"),
    )

    # Intel iGPU compute (XPU or OpenVINO) on Linux picks Quick Sync first, then Intel VA-API.
    for compute_device in ("xpu:0", "openvino:8680677d060000000002000000000000"):
        cands = hw_video.candidate_hw_av1_encoders(
            compute_device=compute_device, platform_name="linux", drm_devices=intel_drm
        )
        assert [c.encoder for c in cands[:2]] == ["av1_qsv", "av1_vaapi"]
        assert cands[0].device == "/dev/dri/renderD128"
        assert cands[1].device == "/dev/dri/renderD128"

    # Intel iGPU compute on Windows picks Quick Sync first.
    win_cands = hw_video.candidate_hw_av1_encoders(
        compute_device="openvino:8680677d060000000002000000000000", platform_name="win32"
    )
    assert win_cands[0].encoder == "av1_qsv"

    # When av1_qsv probe fails on Linux Intel iGPU, fall back to av1_vaapi with Intel ICQ mode.
    monkeypatch.setenv(hw_video.HW_AV1_ENCODE_ENV, "auto")
    monkeypatch.setattr(hw_video, "discover_linux_vaapi_devices", lambda: intel_drm)
    monkeypatch.setattr(
        hw_video, "encoder_available", lambda name: name in {"av1_qsv", "av1_vaapi", "libsvtav1"}
    )
    monkeypatch.setattr(
        hw_video, "_probe_encoder_frames", lambda cand, **kw: cand.encoder == "av1_vaapi"
    )

    spec = hw_video.resolve_av1_encode_spec(
        crf=18, compute_device="xpu:0", platform_name="linux", fast_export=True
    )
    assert spec.encoder == "av1_vaapi"
    assert spec.device == "/dev/dri/renderD128"
    assert spec.options["rc_mode"] == "ICQ"


def test_qsv_hwaccel_uses_child_device_and_gates_royalty_free_decode(monkeypatch):
    from types import SimpleNamespace

    from localsr.core import hw_video

    calls: list[tuple[tuple, dict]] = []

    def fake_hwaccel(*args, **kwargs):
        calls.append((args, kwargs))
        return SimpleNamespace(args=args, kwargs=kwargs)

    fake_av = SimpleNamespace(
        codec=SimpleNamespace(
            hwaccel=SimpleNamespace(
                hwdevices_available=lambda: ["qsv", "vaapi"],
                HWAccel=fake_hwaccel,
            )
        )
    )
    monkeypatch.setitem(sys.modules, "av", fake_av)

    # QSV encode hwaccel must pass render node via child_device, not device.
    enc_hw = hw_video.make_encode_hwaccel("av1_qsv", device="/dev/dri/renderD128")
    assert enc_hw is not None
    assert calls[-1] == (
        ("qsv",),
        {
            "device": None,
            "options": {"child_device": "/dev/dri/renderD128"},
            "allow_software_fallback": False,
        },
    )

    # Opt-in QSV decode allows royalty-free AV1/VP9 (including libdav1d) and refuses H.264/HEVC.
    monkeypatch.setenv(hw_video.HW_DECODE_ENV, "qsv")
    monkeypatch.setenv(hw_video.HW_DEVICE_ENV, "/dev/dri/renderD128")
    assert hw_video.selected_hw_decode_backend("av1", platform_name="linux") == "qsv"
    assert hw_video.selected_hw_decode_backend("libdav1d", platform_name="linux") == "qsv"
    assert hw_video.selected_hw_decode_backend("vp9", platform_name="win32") == "qsv"
    assert hw_video.selected_hw_decode_backend("h264", platform_name="linux") is None
    assert hw_video.selected_hw_decode_backend("hevc", platform_name="win32") is None

    dec_hw = hw_video.make_decode_hwaccel("av1", platform_name="linux")
    assert dec_hw is not None
    assert calls[-1] == (
        ("qsv",),
        {
            "device": None,
            "options": {"child_device": "/dev/dri/renderD128"},
            "allow_software_fallback": False,
            "is_hw_owned": False,
        },
    )
