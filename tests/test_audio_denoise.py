"""Tests for video speech audio denoising (DeepFilterNet3 pipeline & test double)."""

from __future__ import annotations

import shutil
import threading
from fractions import Fraction
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
import torch
from torch import nn

from localsr.core.audio_denoise import (
    AUDIO_DENOISER_FACTORIES,
    DeepFilterNet3Denoiser,
    DPDFNetDenoiser,
    _denoise_one_stream,
    denoise_video_audio,
    load_denoiser,
)
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.model_catalog import (
    AUDIO_CATALOG_BY_ID,
    AUDIO_MODEL_CATALOG,
    DEFAULT_AUDIO_MODEL_ID,
)
from localsr.core.video_io import probe_video
from localsr.core.video_pipeline import VideoJobConfig, run_video_job

REPO_ROOT = Path(__file__).resolve().parent.parent
DF3_ARCHIVE = REPO_ROOT / ".cache" / "DeepFilterNet3_onnx.tar.gz"
DPDFNET_MODEL = REPO_ROOT / ".cache" / "dpdfnet8_48khz_hr.onnx"


class _DummyModel(nn.Module):
    def __init__(self, scale: int) -> None:
        super().__init__()
        self.scale = scale

    def forward(self, x: torch.Tensor) -> torch.Tensor:
        return torch.nn.functional.interpolate(x, scale_factor=self.scale, mode="nearest")


class _DummyAdapter:
    def __init__(self, scale: int = 2) -> None:
        self.model_info = NormalizedModelInfo(
            architecture="Dummy",
            scale=scale,
            in_channels=3,
            out_channels=3,
            tiling_supported=True,
            half_supported=False,
            size_requirements_min=1,
            size_requirements_mult=1,
            filename="dummy.pth",
            warnings=[],
        )

    def load(self, path, device, precision):
        return _DummyModel(self.model_info.scale).to(device).to(precision), None

    def release(self) -> None:
        pass


class _ToneKeepingStubDenoiser:
    """Test double that removes high-frequency white noise while keeping speech-band tones."""

    sample_rate = 48_000

    def __init__(self, cutoff_hz: float = 1_500.0) -> None:
        self.cutoff_hz = cutoff_hz
        self.calls = 0

    def denoise_mono(
        self,
        samples: np.ndarray,
        *,
        cancel_event: threading.Event | None = None,
        progress_cb=None,
    ) -> np.ndarray:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        self.calls += 1
        freqs = np.fft.rfftfreq(len(samples), d=1.0 / self.sample_rate)
        spec = np.fft.rfft(samples.astype(np.float32, copy=False))
        # Suppress white noise above the voice tone band while keeping <= cutoff_hz.
        spec[freqs > self.cutoff_hz] *= 0.02
        out = np.fft.irfft(spec, n=len(samples)).astype(np.float32)
        if progress_cb is not None:
            progress_cb(len(samples), max(1, len(samples)))
        return np.clip(out, -1.0, 1.0)

    def denoise_channels(
        self,
        channels: np.ndarray,
        *,
        cancel_event: threading.Event | None = None,
        progress_cb=None,
    ) -> np.ndarray:
        out = np.empty_like(channels, dtype=np.float32)
        for ch_idx in range(channels.shape[0]):
            out[ch_idx] = self.denoise_mono(
                channels[ch_idx], cancel_event=cancel_event, progress_cb=progress_cb
            )
        return out


def _make_video_with_tone_and_noise(
    path: Path,
    *,
    container_format: str = "matroska",
    audio_codec: str = "flac",
    sample_rate: int = 48_000,
    channels: int = 1,
    duration_seconds: float = 1.5,
    fps: int = 12,
    speech_like: bool = False,
    noise_std: float = 0.12,
    include_audio: bool = True,
) -> tuple[Path, np.ndarray | None]:
    """Create a deterministic VP9 video with tone + white noise (mono/stereo) or silent."""
    n_frames = max(2, int(round(duration_seconds * fps)))
    n_samples = int(round(duration_seconds * sample_rate))
    clean_signal: np.ndarray | None = None

    container = av.open(str(path), mode="w", format=container_format)
    video = container.add_stream("libvpx-vp9", rate=Fraction(fps, 1))
    video.width = 32
    video.height = 24
    video.pix_fmt = "yuv420p"
    video.options = {"crf": "20", "b": "0", "deadline": "realtime", "cpu-used": "8"}

    pending_video_packets = []
    for idx in range(n_frames):
        rgb = np.full((24, 32, 3), (idx * 23) % 240, dtype=np.uint8)
        rgb[:, :, 1] = 255 - ((idx * 19) % 240)
        vframe = av.VideoFrame.from_ndarray(rgb, format="rgb24")
        vframe.pts = idx
        pending_video_packets.extend(video.encode(vframe))

    if include_audio:
        t = np.arange(n_samples, dtype=np.float32) / float(sample_rate)
        if speech_like:
            env = 0.5 + 0.5 * np.sin(2.0 * np.pi * 3.2 * t)
            f0 = 180.0 + 35.0 * np.sin(2.0 * np.pi * 2.1 * t)
            phase = 2.0 * np.pi * np.cumsum(f0) / float(sample_rate)
            clean_mono = (
                0.25
                * env
                * (np.sin(phase) + 0.5 * np.sin(2.0 * phase) + 0.25 * np.sin(3.0 * phase))
            )
        else:
            clean_mono = 0.35 * np.sin(2.0 * np.pi * 440.0 * t)
        rng = np.random.default_rng(seed=137)
        noise = rng.normal(0.0, noise_std, size=(channels, n_samples)).astype(np.float32)
        clean_signal = np.tile(clean_mono, (channels, 1)).astype(np.float32)
        if channels == 2:
            clean_signal[1] *= 0.8
        noisy = np.clip(clean_signal + noise, -0.98, 0.98)

        layout = "stereo" if channels == 2 else "mono"
        audio = container.add_stream(audio_codec, rate=sample_rate)
        audio.codec_context.layout = layout
        if not audio.codec_context.is_open:
            audio.codec_context.open()
        target_fmt = "fltp" if audio_codec == "libopus" else "s16"
        resampler = av.AudioResampler(format=target_fmt, layout=layout, rate=sample_rate)
        chunk = 960
        written = 0
        for pos in range(0, n_samples, chunk):
            piece = np.ascontiguousarray(noisy[:, pos : pos + chunk], dtype=np.float32)
            aframe = av.AudioFrame.from_ndarray(piece, format="fltp", layout=layout)
            aframe.sample_rate = sample_rate
            aframe.pts = pos
            aframe.time_base = Fraction(1, sample_rate)
            for resampled in resampler.resample(aframe):
                resampled.pts = written
                resampled.time_base = Fraction(1, sample_rate)
                written += resampled.samples
                for packet in audio.encode(resampled):
                    container.mux(packet)
        for resampled in resampler.resample(None):
            resampled.pts = written
            resampled.time_base = Fraction(1, sample_rate)
            written += resampled.samples
            for packet in audio.encode(resampled):
                container.mux(packet)
        for packet in audio.encode():
            container.mux(packet)

    for packet in pending_video_packets:
        container.mux(packet)
    for packet in video.encode():
        container.mux(packet)
    container.close()
    return path, clean_signal


def _read_audio_arrays(path: Path) -> tuple[int, np.ndarray]:
    """Decode all samples of the first audio stream as (channels, samples) float32."""
    with av.open(str(path), mode="r") as container:
        audio_streams = list(container.streams.audio)
        assert audio_streams, f"expected an audio stream in {path}"
        stream = audio_streams[0]
        sample_rate = int(stream.rate or stream.codec_context.sample_rate)
        channels = int(stream.codec_context.channels)
        layout = "stereo" if channels == 2 else "mono"
        resampler = av.AudioResampler(format="fltp", layout=layout, rate=sample_rate)
        chunks: list[np.ndarray] = []
        for frame in container.decode(stream):
            for converted in resampler.resample(frame):
                chunks.append(converted.to_ndarray().astype(np.float32))
        for converted in resampler.resample(None):
            chunks.append(converted.to_ndarray().astype(np.float32))
        return sample_rate, np.concatenate(chunks, axis=1)


def _tone_and_noise_metrics(
    samples: np.ndarray, sample_rate: int, tone_hz: float = 440.0
) -> tuple[float, float]:
    """Return (tone magnitude around tone_hz, mean noise power above 2 kHz)."""
    mono = samples[0]
    freqs = np.fft.rfftfreq(len(mono), d=1.0 / sample_rate)
    mag = np.abs(np.fft.rfft(mono)) / max(1, len(mono))
    tone_mask = np.abs(freqs - tone_hz) <= 15.0
    high_noise_mask = freqs > 2_000.0
    return float(mag[tone_mask].max()), float(np.mean(mag[high_noise_mask] ** 2))


@pytest.mark.parametrize("channels,sample_rate", [(1, 48_000), (2, 44_100), (1, 11_025)])
def test_audio_cleanup_reduces_noise_keeps_tone_and_preserves_video(
    tmp_path: Path, channels: int, sample_rate: int
) -> None:
    src = tmp_path / "noisy.mkv"
    out = tmp_path / "clean.mkv"
    _make_video_with_tone_and_noise(
        src,
        sample_rate=sample_rate,
        channels=channels,
        duration_seconds=1.5,
        fps=12,
    )
    stub = _ToneKeepingStubDenoiser()
    progress_events: list[tuple[int, int, float, float | None]] = []
    adapter = _DummyAdapter(scale=2)
    engine = InferenceEngine(adapter)

    run_video_job(
        VideoJobConfig(
            video_path=str(src),
            model_path="dummy.pth",
            output_video_path=str(out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            container="mkv",
            video_codec="vp9",
            audio_denoise=True,
            audio_denoiser=stub,
        ),
        engine=engine,
        cancel_event=threading.Event(),
        audio_progress_cb=lambda done, total, elapsed, rem: progress_events.append(
            (done, total, elapsed, rem)
        ),
    )

    assert stub.calls >= channels
    assert progress_events and progress_events[-1][0] <= progress_events[-1][1]

    in_probe = probe_video(str(src))
    out_probe = probe_video(str(out))
    assert in_probe.has_audio is True
    assert out_probe.has_audio is True
    assert out_probe.frame_count == in_probe.frame_count
    assert out_probe.fps == pytest.approx(in_probe.fps, abs=0.05)
    assert out_probe.width == in_probe.width * 2
    assert out_probe.height == in_probe.height * 2

    in_rate, in_audio = _read_audio_arrays(src)
    out_rate, out_audio = _read_audio_arrays(out)
    assert out_rate == in_rate
    assert out_audio.shape[0] == channels
    assert abs(out_audio.shape[1] - in_audio.shape[1]) <= max(128, in_rate // 20)

    in_tone, in_noise_pwr = _tone_and_noise_metrics(in_audio, in_rate)
    out_tone, out_noise_pwr = _tone_and_noise_metrics(out_audio, out_rate)
    assert out_tone > 0.7 * in_tone
    assert out_noise_pwr < 0.05 * in_noise_pwr


def test_audio_cleanup_skips_silent_video_and_supports_mp4_opus(tmp_path: Path) -> None:
    silent_src = tmp_path / "silent.mkv"
    silent_out = tmp_path / "silent_out.mkv"
    _make_video_with_tone_and_noise(silent_src, include_audio=False)
    assert probe_video(str(silent_src)).has_audio is False

    stub = _ToneKeepingStubDenoiser()
    adapter = _DummyAdapter(scale=2)
    engine = InferenceEngine(adapter)
    run_video_job(
        VideoJobConfig(
            video_path=str(silent_src),
            model_path="dummy.pth",
            output_video_path=str(silent_out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            container="mkv",
            video_codec="vp9",
            audio_denoise=True,
            audio_denoiser=stub,
        ),
        engine=engine,
        cancel_event=threading.Event(),
    )
    assert stub.calls == 0
    assert probe_video(str(silent_out)).has_audio is False

    mp4_src = tmp_path / "noisy.mp4"
    mp4_out = tmp_path / "clean.mp4"
    _make_video_with_tone_and_noise(
        mp4_src,
        container_format="mp4",
        audio_codec="libopus",
        sample_rate=48_000,
        channels=2,
    )
    run_video_job(
        VideoJobConfig(
            video_path=str(mp4_src),
            model_path="dummy.pth",
            output_video_path=str(mp4_out),
            model_info=adapter.model_info,
            device_str="cpu",
            precision_str="fp32",
            tile_size=64,
            halo=0,
            safe_memory=False,
            container="mp4",
            video_codec="vp9",
            audio_denoise=True,
            audio_denoiser=stub,
        ),
        engine=engine,
        cancel_event=threading.Event(),
    )
    assert stub.calls > 0
    assert probe_video(str(mp4_out)).has_audio is True


def test_audio_cleanup_cancels_cleanly(tmp_path: Path) -> None:
    src = tmp_path / "noisy.mkv"
    cleaned = tmp_path / "cleaned.mkv"
    _make_video_with_tone_and_noise(src)
    cancel_event = threading.Event()
    cancel_event.set()
    with pytest.raises(InterruptedError, match="cancelled"):
        denoise_video_audio(
            str(src),
            cleaned,
            _ToneKeepingStubDenoiser(),
            cancel_event=cancel_event,
        )


@pytest.mark.skipif(not DF3_ARCHIVE.is_file(), reason="DeepFilterNet3 archive not cached locally")
def test_real_deepfilternet3_onnx_denoises_speech_across_chunks(tmp_path: Path) -> None:
    bundle = tmp_path / "deepfilternet3"
    bundle.mkdir()
    shutil.copy2(DF3_ARCHIVE, bundle / DF3_ARCHIVE.name)

    src = tmp_path / "speech.mkv"
    out = tmp_path / "speech_clean.mkv"
    # 10.5 s spans more than one 8.0 s chunk to exercise overlap + 480-sample crossfade.
    _make_video_with_tone_and_noise(
        src,
        sample_rate=48_000,
        channels=1,
        duration_seconds=10.5,
        fps=4,
        speech_like=True,
        noise_std=0.04,
    )
    denoiser = DeepFilterNet3Denoiser(bundle)
    denoise_video_audio(str(src), out, denoiser)

    in_rate, in_audio = _read_audio_arrays(src)
    out_rate, out_audio = _read_audio_arrays(out)
    assert out_rate == in_rate == 48_000
    assert abs(out_audio.shape[1] - in_audio.shape[1]) <= 64

    freqs = np.fft.rfftfreq(out_audio.shape[1], d=1.0 / out_rate)
    in_spec = np.abs(np.fft.rfft(in_audio[0])) / out_audio.shape[1]
    out_spec = np.abs(np.fft.rfft(out_audio[0])) / out_audio.shape[1]
    speech_band = (freqs >= 120.0) & (freqs <= 700.0)
    noise_band = freqs > 4_000.0
    assert float(out_spec[speech_band].max()) > 0.6 * float(in_spec[speech_band].max())
    assert float(np.mean(out_spec[noise_band] ** 2)) < 0.05 * float(
        np.mean(in_spec[noise_band] ** 2)
    )


def test_audio_denoiser_registry_dispatches_and_rejects_unknown(
    tmp_path: Path, monkeypatch
) -> None:
    assert AUDIO_DENOISER_FACTORIES["deepfilternet3"] is DeepFilterNet3Denoiser
    assert AUDIO_DENOISER_FACTORIES["dpdfnet"] is DPDFNetDenoiser

    seen: list[tuple[str, Path]] = []

    def fake_df3(path: Path) -> _ToneKeepingStubDenoiser:
        seen.append(("deepfilternet3", path))
        return _ToneKeepingStubDenoiser()

    def fake_dpdf(path: Path) -> _ToneKeepingStubDenoiser:
        seen.append(("dpdfnet", path))
        return _ToneKeepingStubDenoiser()

    monkeypatch.setitem(AUDIO_DENOISER_FACTORIES, "deepfilternet3", fake_df3)
    monkeypatch.setitem(AUDIO_DENOISER_FACTORIES, "dpdfnet", fake_dpdf)

    df3_dir = tmp_path / "df3"
    df3_dir.mkdir()
    (df3_dir / "DeepFilterNet3_onnx.tar.gz").write_bytes(b"stub")
    load_denoiser("deepfilternet3", df3_dir, filenames=["DeepFilterNet3_onnx.tar.gz"])

    dpdf_dir = tmp_path / "dpdf"
    dpdf_dir.mkdir()
    (dpdf_dir / "dpdfnet8_48khz_hr.onnx").write_bytes(b"stub")
    load_denoiser("dpdfnet", dpdf_dir, filenames=["dpdfnet8_48khz_hr.onnx"])

    assert seen == [
        ("deepfilternet3", df3_dir / "DeepFilterNet3_onnx.tar.gz"),
        ("dpdfnet", dpdf_dir / "dpdfnet8_48khz_hr.onnx"),
    ]
    with pytest.raises(ValueError, match="Unsupported audio cleanup engine"):
        load_denoiser("unknown_engine", tmp_path)


def test_audio_catalog_uniqueness_default_and_export() -> None:
    import importlib.util
    import json

    assert DEFAULT_AUDIO_MODEL_ID in AUDIO_CATALOG_BY_ID
    assert len({m.model_id for m in AUDIO_MODEL_CATALOG}) == len(AUDIO_MODEL_CATALOG)
    assert len({m.family for m in AUDIO_MODEL_CATALOG}) == len(AUDIO_MODEL_CATALOG)
    assert all(m.summary for m in AUDIO_MODEL_CATALOG)

    spec = importlib.util.spec_from_file_location(
        "export_desktop_catalog", REPO_ROOT / "scripts" / "export_desktop_catalog.py"
    )
    assert spec and spec.loader
    exporter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(exporter)

    manifest = exporter.build_manifest()
    by_id = {entry["model_id"]: entry for entry in manifest["audio_models"]}
    assert set(by_id) == {"deepfilternet3", "dpdfnet8_48khz_hr"}
    assert by_id["deepfilternet3"]["engine_id"] == "localsr.audio.deepfilternet3"
    assert by_id["dpdfnet8_48khz_hr"]["engine_id"] == "localsr.audio.dpdfnet"
    assert by_id["dpdfnet8_48khz_hr"]["summary"] == "Stronger speech noise removal"
    shipped = json.loads(
        (REPO_ROOT / "desktop" / "src-tauri" / "resources" / "model-catalog.json").read_text()
    )
    assert shipped == manifest


@pytest.mark.skipif(not DPDFNET_MODEL.is_file(), reason="DPDFNet ONNX model not cached locally")
def test_real_dpdfnet_onnx_denoises_speech_and_lowers_gap_noise(tmp_path: Path) -> None:
    bundle = tmp_path / "dpdfnet8_48khz_hr"
    bundle.mkdir()
    shutil.copy2(DPDFNET_MODEL, bundle / DPDFNET_MODEL.name)

    sr = 48_000
    duration_s = 4.0
    n_samples = int(duration_s * sr)
    t = np.arange(n_samples, dtype=np.float32) / float(sr)
    env = 0.5 + 0.5 * np.sin(2.0 * np.pi * 3.2 * t)
    f0 = 180.0 + 35.0 * np.sin(2.0 * np.pi * 2.1 * t)
    phase = 2.0 * np.pi * np.cumsum(f0) / float(sr)
    speech = (
        0.25 * env * (np.sin(phase) + 0.5 * np.sin(2.0 * phase) + 0.25 * np.sin(3.0 * phase))
    ).astype(np.float32)
    # Silent gap in [1.5s, 2.5s] so noise suppression can be measured cleanly without speech.
    gap_start, gap_end = int(1.5 * sr), int(2.5 * sr)
    speech[gap_start:gap_end] = 0.0
    rng = np.random.default_rng(seed=271)
    noisy = np.clip(speech + rng.normal(0.0, 0.04, size=n_samples).astype(np.float32), -0.98, 0.98)

    denoiser = load_denoiser("dpdfnet", bundle, filenames=[DPDFNET_MODEL.name])
    out = denoiser.denoise_channels(noisy[None, :])

    assert out.shape == (1, n_samples)
    assert np.all(np.isfinite(out))

    # Measure inside the interior of the silent gap (avoiding edge transitions).
    inner = slice(gap_start + 2400, gap_end - 2400)
    in_gap_energy = float(np.mean(noisy[inner] ** 2))
    out_gap_energy = float(np.mean(out[0, inner] ** 2))
    assert out_gap_energy < 0.05 * in_gap_energy


def test_denoise_video_audio_cleans_all_audio_tracks_without_crashing(tmp_path: Path) -> None:
    src = tmp_path / "dual_audio.mkv"
    cleaned = tmp_path / "cleaned.mkv"
    with av.open(str(src), mode="w", format="matroska") as container:
        vstream = container.add_stream("ffv1", rate=12)
        vstream.width, vstream.height, vstream.pix_fmt = 32, 24, "yuv420p"
        a0 = container.add_stream("flac", rate=48_000)
        a0.codec_context.layout = "mono"
        a0.metadata["language"] = "eng"
        a1 = container.add_stream("flac", rate=44_100)
        a1.codec_context.layout = "stereo"
        a1.metadata["language"] = "deu"

        for i in range(6):
            vf = av.VideoFrame.from_ndarray(
                np.full((24, 32, 3), i * 30, dtype=np.uint8), format="rgb24"
            )
            for pkt in vstream.encode(vf):
                container.mux(pkt)

        t0 = np.arange(24_000, dtype=np.float32) / 48_000.0
        pcm0 = (np.sin(2 * np.pi * 440.0 * t0) * 12_000).astype(np.int16)[None, :]
        af0 = av.AudioFrame.from_ndarray(pcm0, format="s16", layout="mono")
        af0.sample_rate = 48_000
        af0.pts = 0
        for pkt in a0.encode(af0):
            container.mux(pkt)

        t1 = np.arange(22_050, dtype=np.float32) / 44_100.0
        wave1 = (np.sin(2 * np.pi * 880.0 * t1) * 10_000).astype(np.int16)
        pcm1 = np.stack([wave1, -wave1], axis=0)
        af1 = av.AudioFrame.from_ndarray(pcm1, format="s16p", layout="stereo")
        af1.sample_rate = 44_100
        af1.pts = 0
        for pkt in a1.encode(af1):
            container.mux(pkt)

        for stream in (vstream, a0, a1):
            for pkt in stream.encode(None):
                container.mux(pkt)

    stub = _ToneKeepingStubDenoiser()
    assert denoise_video_audio(src, cleaned, stub) is True
    assert stub.calls >= 2

    with av.open(str(cleaned)) as out:
        audio_streams = [s for s in out.streams if s.type == "audio"]
        assert len(audio_streams) == 2
        assert audio_streams[0].rate == 48_000
        assert audio_streams[0].codec_context.channels == 1
        assert audio_streams[0].metadata.get("language") == "eng"
        assert audio_streams[1].rate == 44_100
        assert audio_streams[1].codec_context.channels == 2
        assert audio_streams[1].metadata.get("language") == "deu"

        for idx, st in enumerate(audio_streams):
            if idx > 0:
                out.seek(0)
            decoded = [f.to_ndarray() for f in out.decode(st) if f.samples > 0]
            assert decoded, f"track {idx} had no audio frames"
            total_samples = sum(arr.shape[-1] for arr in decoded)
            assert total_samples > 15_000


def _rms_db(samples: np.ndarray) -> float:
    return float(20.0 * np.log10(np.sqrt(np.mean(samples.astype(np.float64) ** 2) + 1e-12)))


def test_dpdfnet_stateful_onset_matches_midfile_after_silence_and_is_sample_exact() -> None:
    """A streaming DPDFNet session with causal attack lag after silence must warm up before onsets."""
    from localsr.core.audio_denoise import _vorbis_window

    class _AttackLagSession:
        """Simulates DPDFNet's causal state lag: cold start (~-9 dB) and post-silence (~-15 dB)."""

        def run(self, _outputs, feed):
            spec = next(v for k, v in feed.items() if k == "spec")
            state = next(v for k, v in feed.items() if k == "state").copy()
            energy = float(np.sqrt(np.mean(spec**2)))
            # state[0] tracks smoothed activity (like erb_norm / RNN speech gate).
            # state[1:] hold the 4-frame causal lookahead buffer of spectra.
            activity = float(state[0])
            if energy > 1.0:
                activity = 0.85 * activity + 0.15 * 1.0
            else:
                activity = 0.90 * activity - 0.10 * 0.5
            state[0] = np.float32(np.clip(activity, -0.5, 1.0))
            gain = float(
                np.clip(0.25 + 0.75 * max(0.0, activity) if activity >= 0.0 else 0.15, 0.15, 1.0)
            )
            # 4-frame lookahead delay stored in state[1:]
            bins = spec.shape[-2] * 2
            buf = state[1 : 1 + 4 * bins].reshape(4, spec.shape[-2], 2)
            delayed = buf[0].copy()
            buf[:-1] = buf[1:]
            buf[-1] = spec[0, 0]
            state[1 : 1 + 4 * bins] = buf.reshape(-1)
            out_spec = (delayed * gain)[None, None, :, :].astype(np.float32)
            return out_spec, state

    denoiser = object.__new__(DPDFNetDenoiser)
    denoiser.sample_rate = 48_000
    denoiser._session = _AttackLagSession()
    denoiser._in_spec_name = "spec"
    denoiser._in_state_name = "state"
    denoiser._out_spec_name = "out_spec"
    denoiser._out_state_name = "out_state"
    denoiser._freq_bins = 481
    denoiser._win_len = 960
    denoiser._hop_size = 480
    denoiser._window = _vorbis_window(960)
    denoiser._window_sq = denoiser._window * denoiser._window
    denoiser._init_state = np.zeros(1 + 4 * 481 * 2, dtype=np.float32)

    sr = 48_000
    t = np.arange(2 * sr, dtype=np.float32) / sr
    sentence = (0.25 * np.sin(2 * np.pi * 300.0 * t) + 0.15 * np.sin(2 * np.pi * 700.0 * t)).astype(
        np.float32
    )
    mid_in = np.concatenate([sentence, sentence])
    at0_in = sentence.copy()
    at2_in = np.concatenate([np.zeros(2 * sr, dtype=np.float32), sentence])

    mid_out = denoiser.denoise_mono(mid_in)[2 * sr :]
    at0_out = denoiser.denoise_mono(at0_in)
    at2_full = denoiser.denoise_mono(at2_in)
    at2_out = at2_full[2 * sr :]

    assert len(at0_out) == len(at0_in)
    assert len(at2_full) == len(at2_in)
    onset = int(0.2 * sr)
    assert abs(_rms_db(at0_out[:onset]) - _rms_db(mid_out[:onset])) <= 1.0
    assert abs(_rms_db(at2_out[:onset]) - _rms_db(mid_out[:onset])) <= 1.0
    assert _rms_db(at2_full[int(1.85 * sr) : int(1.98 * sr)]) < -60.0


@pytest.mark.skipif(not DPDFNET_MODEL.is_file(), reason="DPDFNet ONNX model not cached locally")
def test_real_dpdfnet_onnx_preserves_speech_onset_at_0s_and_after_2s_silence(
    tmp_path: Path,
) -> None:
    import subprocess

    say = shutil.which("say")
    espeak = shutil.which("espeak-ng") or shutil.which("espeak")
    wav_path = tmp_path / "sentence.wav"
    if say:
        subprocess.run(
            [
                say,
                "-o",
                str(wav_path),
                "--file-format=WAVE",
                "--data-format=LEF32@48000",
                "She heard a faint whisper right after digital silence.",
            ],
            check=True,
            timeout=15,
        )
    elif espeak:
        subprocess.run(
            [espeak, "-w", str(wav_path), "She heard a faint whisper right after digital silence."],
            check=True,
            timeout=15,
        )
    else:
        pytest.skip("no local TTS command available to synthesize clean test sentence")

    with av.open(str(wav_path)) as container:
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="fltp", layout="mono", rate=48_000)
        parts = [
            rf.to_ndarray()[0]
            for frame in container.decode(stream)
            for rf in resampler.resample(frame)
        ]
        parts.extend(rf.to_ndarray()[0] for rf in resampler.resample(None))
    raw = np.concatenate(parts).astype(np.float32)
    # Normalize to typical quiet speech RMS (-30 dBFS) and trim right to the onset.
    raw = raw / (np.sqrt(np.mean(raw**2)) + 1e-12) * 0.032
    sr = 48_000
    win = sr // 50
    start = next(
        (i for i in range(0, len(raw) - win, win // 2) if _rms_db(raw[i : i + win]) > -45.0),
        0,
    )
    sentence = raw[start : start + 2 * sr]
    assert len(sentence) == 2 * sr

    mid_in = np.concatenate([sentence, sentence])
    at0_in = sentence.copy()
    at2_in = np.concatenate([np.zeros(2 * sr, dtype=np.float32), sentence])

    denoiser = load_denoiser("dpdfnet", DPDFNET_MODEL.parent, filenames=[DPDFNET_MODEL.name])
    mid_out = denoiser.denoise_mono(mid_in)[2 * sr :]
    at0_out = denoiser.denoise_mono(at0_in)
    at2_full = denoiser.denoise_mono(at2_in)
    at2_out = at2_full[2 * sr :]

    assert len(at0_out) == len(at0_in)
    assert len(at2_full) == len(at2_in)
    for seconds in (0.1, 0.2):
        onset = int(seconds * sr)
        assert abs(_rms_db(at0_out[:onset]) - _rms_db(mid_out[:onset])) <= 1.0
        assert abs(_rms_db(at2_out[:onset]) - _rms_db(mid_out[:onset])) <= 1.0


class _IdentityDenoiser:
    """Test double returning 48 kHz audio unchanged while honoring cancellation."""

    sample_rate = 48_000

    def __init__(self, *, cancel_after_calls: int | None = None) -> None:
        self.calls = 0
        self.cancel_after_calls = cancel_after_calls

    def denoise_channels(
        self,
        channels: np.ndarray,
        *,
        cancel_event: threading.Event | None = None,
        progress_cb=None,
    ) -> np.ndarray:
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        self.calls += 1
        if (
            self.cancel_after_calls is not None
            and self.calls >= self.cancel_after_calls
            and cancel_event is not None
        ):
            cancel_event.set()
        if progress_cb is not None:
            progress_cb(channels.shape[1], max(1, channels.shape[1]))
        return channels.astype(np.float32, copy=True)


@pytest.mark.parametrize(
    ("middle_rate", "middle_format"),
    [(44_100, "s16"), (48_000, "fltp"), (44_100, "fltp")],
)
def test_denoise_stream_handles_decoded_format_changes(middle_rate, middle_format):
    rate = 48_000
    initial_offset = Fraction(1, 4)
    segment_duration = Fraction(1, 5)
    frames = []
    expected_tones = []
    for idx, (frame_rate, sample_format) in enumerate(
        [(rate, "s16"), (middle_rate, middle_format), (rate, "s16")]
    ):
        frequency = 400 * (idx + 1)
        t = np.arange(int(segment_duration * frame_rate)) / frame_rate
        tone = (0.5 * np.sin(2 * np.pi * frequency * t)).astype(np.float32)
        pcm = (tone * 32768).astype(np.int16) if sample_format == "s16" else tone
        frame = av.AudioFrame.from_ndarray(pcm[None, :], format=sample_format, layout="mono")
        frame.sample_rate = frame_rate
        frame.time_base = Fraction(1, frame_rate)
        frame.pts = int((initial_offset + idx * segment_duration) * frame_rate)
        frames.append(frame)
        expected_tones.append(
            0.5 * np.sin(2 * np.pi * frequency * np.arange(int(segment_duration * rate)) / rate)
        )

    stream = SimpleNamespace(
        rate=rate,
        codec_context=SimpleNamespace(channels=1, layout=av.AudioLayout("mono")),
        metadata={},
    )
    src = SimpleNamespace(decode=lambda stream: iter(frames))
    buffer = BytesIO()
    with av.open(buffer, mode="w", format="matroska") as out:
        _denoise_one_stream(
            src,
            stream,
            out,
            _IdentityDenoiser(),
            stream_idx=0,
            est_samples_per_stream=int(3 * segment_duration * rate),
            total_est_work=int(3 * segment_duration * rate),
            cancel_event=None,
            progress_cb=None,
        )

    buffer.seek(0)
    with av.open(buffer) as result:
        output_stream = result.streams.audio[0]
        assert output_stream.rate == rate
        decoded = list(result.decode(output_stream))
    assert decoded[0].pts * decoded[0].time_base == initial_offset
    actual = np.concatenate([frame.to_ndarray()[0] for frame in decoded]) / 32768.0
    expected = np.concatenate(expected_tones)
    assert len(actual) == len(expected)
    # Keep away from resampler filter skirts at the transitions.
    segment_samples = int(segment_duration * rate)
    for idx in range(3):
        interior = slice(idx * segment_samples + 480, (idx + 1) * segment_samples - 480)
        np.testing.assert_allclose(actual[interior], expected[interior], atol=0.005)


def _write_timestamped_audio_mkv(
    path: Path,
    segments: list[tuple[float, np.ndarray]],
    *,
    sample_rate: int = 48_000,
    codec: str = "flac",
) -> None:
    """Write mono int16 audio segments with explicit per-segment start timestamps."""
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream(codec, rate=sample_rate)
        stream.codec_context.layout = "mono"
        for start_s, samples in segments:
            pcm = np.ascontiguousarray(samples, dtype=np.int16)
            if pcm.ndim == 1:
                pcm = pcm[None, :]
            frame = av.AudioFrame.from_ndarray(pcm, format="s16", layout="mono")
            frame.sample_rate = sample_rate
            frame.time_base = Fraction(1, sample_rate)
            frame.pts = round(start_s * sample_rate)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)


def _decode_audio_with_start(path: Path) -> tuple[int, float, np.ndarray]:
    """Decode first audio track and return (sample_rate, first_pts_seconds, float32_pcm)."""
    with av.open(str(path), mode="r") as container:
        stream = container.streams.audio[0]
        sample_rate = int(stream.rate or stream.codec_context.sample_rate)
        channels = int(stream.codec_context.channels)
        layout = "stereo" if channels == 2 else "mono"
        resampler = av.AudioResampler(format="fltp", layout=layout, rate=sample_rate)
        first_pts_s: float | None = None
        chunks: list[np.ndarray] = []
        for frame in container.decode(stream):
            if first_pts_s is None and frame.pts is not None and frame.time_base is not None:
                first_pts_s = float(frame.pts * frame.time_base)
            for converted in resampler.resample(frame):
                if converted.samples > 0:
                    chunks.append(converted.to_ndarray().astype(np.float32))
        for converted in resampler.resample(None):
            if converted.samples > 0:
                chunks.append(converted.to_ndarray().astype(np.float32))
        return sample_rate, first_pts_s or 0.0, np.concatenate(chunks, axis=1)


@pytest.mark.parametrize(
    ("sample_rate", "initial_offset_s"),
    [(48_000, 0.0), (44_100, 0.25)],
)
def test_denoise_video_audio_preserves_timestamp_gaps_and_initial_offset(
    tmp_path: Path, sample_rate: int, initial_offset_s: float
) -> None:
    src = tmp_path / f"gap_{sample_rate}.mkv"
    cleaned = tmp_path / f"gap_{sample_rate}_clean.mkv"
    # 4608 samples matches FLAC's default frame size (~96 ms @ 48 kHz, ~104.5 ms @ 44.1 kHz).
    pulse = np.full(4608, 16_000, dtype=np.int16)
    second_start_s = initial_offset_s + 1.0
    _write_timestamped_audio_mkv(
        src,
        [(initial_offset_s, pulse), (second_start_s, pulse)],
        sample_rate=sample_rate,
        codec="flac",
    )

    assert denoise_video_audio(src, cleaned, _IdentityDenoiser()) is True

    out_rate, first_pts_s, pcm = _decode_audio_with_start(cleaned)
    assert out_rate == sample_rate
    assert first_pts_s == pytest.approx(initial_offset_s, abs=0.002)

    mono = pcm[0]
    expected_total_samples = sample_rate + len(pulse)
    assert abs(len(mono) - expected_total_samples) <= 64
    duration_s = len(mono) / float(sample_rate)
    assert duration_s == pytest.approx(1.0 + len(pulse) / float(sample_rate), abs=0.005)

    # Gap interior must be silent; second pulse must start at initial_offset_s + 1.0 s.
    gap_slice = mono[int(0.15 * sample_rate) : int(0.95 * sample_rate)]
    assert float(np.max(np.abs(gap_slice))) < 1e-3

    loud_after_gap = np.where(np.abs(mono[int(0.5 * sample_rate) :]) > 0.2)[0]
    assert len(loud_after_gap) > len(pulse) // 2
    second_pulse_start_s = first_pts_s + (int(0.5 * sample_rate) + int(loud_after_gap[0])) / float(
        sample_rate
    )
    assert second_pulse_start_s == pytest.approx(second_start_s, abs=0.005)


def test_denoise_video_audio_contiguous_44100_has_no_cumulative_drift(tmp_path: Path) -> None:
    src = tmp_path / "contiguous_44100.mkv"
    cleaned = tmp_path / "contiguous_44100_clean.mkv"
    sample_rate = 44_100
    n_frames = 30
    frame_len = 4608
    total_samples = n_frames * frame_len
    signal = np.zeros(total_samples, dtype=np.int16)
    early_start = 4410  # 0.100 s
    late_start = total_samples - 8820  # ~2.935 s
    signal[early_start : early_start + 2205] = 18_000
    signal[late_start : late_start + 2205] = 18_000

    with av.open(str(src), mode="w", format="matroska") as container:
        stream = container.add_stream("flac", rate=sample_rate)
        stream.codec_context.layout = "mono"
        for idx in range(n_frames):
            pos = idx * frame_len
            frame = av.AudioFrame.from_ndarray(
                signal[pos : pos + frame_len][None, :], format="s16", layout="mono"
            )
            frame.sample_rate = sample_rate
            frame.time_base = Fraction(1, sample_rate)
            frame.pts = pos
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode(None):
            container.mux(pkt)

    assert denoise_video_audio(src, cleaned, _IdentityDenoiser()) is True

    out_rate, first_pts_s, pcm = _decode_audio_with_start(cleaned)
    assert out_rate == sample_rate
    assert first_pts_s == pytest.approx(0.0, abs=0.002)
    mono = pcm[0]
    assert abs(len(mono) - total_samples) <= 32
    assert len(mono) / float(sample_rate) == pytest.approx(
        total_samples / float(sample_rate), abs=0.002
    )

    early_idx = int(np.where(np.abs(mono[: sample_rate // 2]) > 0.25)[0][0])
    late_offset = total_samples - sample_rate
    late_idx = late_offset + int(np.where(np.abs(mono[late_offset:]) > 0.25)[0][0])
    assert abs(early_idx - early_start) <= 32
    assert abs(late_idx - late_start) <= 32


@pytest.mark.parametrize("sample_rate", [48_000, 44_100])
def test_denoise_video_audio_trims_overlapping_timestamps(tmp_path: Path, sample_rate: int) -> None:
    src = tmp_path / f"overlap_{sample_rate}.mkv"
    cleaned = tmp_path / f"overlap_{sample_rate}_clean.mkv"
    n_100ms = sample_rate // 10
    n_50ms = n_100ms // 2
    # [0.000, 0.100): +0.25
    seg0 = np.full(n_100ms, 8_192, dtype=np.int16)
    # [0.010, 0.060): fully overlapped by seg0 -> must be dropped entirely
    seg_dup = np.full(n_50ms, -24_000, dtype=np.int16)
    # [0.050, 0.150): first half overlaps seg0 (-0.75), second half is new (+0.50)
    seg_partial = np.concatenate(
        [
            np.full(n_50ms, -24_576, dtype=np.int16),
            np.full(n_100ms - n_50ms, 16_384, dtype=np.int16),
        ]
    )
    # [0.150, 0.250): contiguous after seg_partial (-0.25)
    seg_next = np.full(n_100ms, -8_192, dtype=np.int16)

    _write_timestamped_audio_mkv(
        src,
        [(0.0, seg0), (0.01, seg_dup), (0.05, seg_partial), (0.15, seg_next)],
        sample_rate=sample_rate,
        codec="pcm_s16le",
    )

    assert denoise_video_audio(src, cleaned, _IdentityDenoiser()) is True

    out_rate, first_pts_s, pcm = _decode_audio_with_start(cleaned)
    assert out_rate == sample_rate
    assert first_pts_s == pytest.approx(0.0, abs=0.002)
    mono = pcm[0]
    expected_samples = int(round(0.25 * sample_rate))
    assert abs(len(mono) - expected_samples) <= 32

    pad = sample_rate // 100  # 10 ms margin away from step edges for resampler filter skirts
    assert float(np.mean(mono[pad : n_100ms - pad])) == pytest.approx(0.25, abs=0.02)
    assert float(np.mean(mono[n_100ms + pad : n_100ms + n_50ms - pad])) == pytest.approx(
        0.50, abs=0.02
    )
    assert float(np.mean(mono[n_100ms + n_50ms + pad : expected_samples - pad])) == pytest.approx(
        -0.25, abs=0.02
    )


@pytest.mark.parametrize("sample_rate", [48_000, 44_100])
def test_denoise_video_audio_cancels_cleanly_during_long_gap(
    tmp_path: Path, sample_rate: int
) -> None:
    src = tmp_path / f"long_gap_{sample_rate}.mkv"
    cleaned = tmp_path / f"long_gap_{sample_rate}_clean.mkv"
    pulse = np.full(4608, 12_000, dtype=np.int16)
    # 10-hour timestamp jump (~1.73B samples at 48 kHz) must not allocate a giant buffer
    # and must honor cancellation while streaming bounded silence chunks.
    _write_timestamped_audio_mkv(
        src,
        [(0.0, pulse), (36_000.0, pulse)],
        sample_rate=sample_rate,
        codec="flac",
    )

    cancel_event = threading.Event()
    denoiser = _IdentityDenoiser(cancel_after_calls=1)
    with pytest.raises(InterruptedError, match="cancelled"):
        denoise_video_audio(src, cleaned, denoiser, cancel_event=cancel_event)

    assert denoiser.calls == 1
    assert not cleaned.exists()
