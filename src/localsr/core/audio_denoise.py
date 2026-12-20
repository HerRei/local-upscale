"""Speech noise suppression for video audio tracks via ONNX Runtime.

Supports DeepFilterNet3 (``enc.onnx``, ``erb_dec.onnx``, ``df_dec.onnx``,
``config.ini``) and DPDFNet (streaming single-file ONNX) on CPU. Audio is
decoded via PyAV (after any system-codec or external-FFmpeg pre-conversion),
resampled to 48 kHz, denoised in overlapping chunks per channel, resampled
back to each track's original sample rate, and written to a lossless FLAC
intermediate for muxing/re-encoding by the selected export path.
"""

from __future__ import annotations

import configparser
import heapq
import math
import shutil
import tarfile
import tempfile
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Protocol

import av
import numpy as np

from .eta import RemainingTime
from .output_publish import owned_temporary

DF3_SAMPLE_RATE = 48000
_CHUNK_SECONDS = 8.0
_LEFT_OVERLAP_SECONDS = 1.0
_RIGHT_OVERLAP_SECONDS = 0.2
_CROSSFADE_SAMPLES = 480


class AudioDenoiser(Protocol):
    """Interface for a 48 kHz multi-channel audio denoiser."""

    def denoise_channels(
        self,
        channels: np.ndarray,
        *,
        cancel_event: threading.Event | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> np.ndarray: ...


@dataclass(frozen=True)
class DeepFilterParams:
    sr: int = 48000
    fft_size: int = 960
    hop_size: int = 480
    nb_erb: int = 32
    nb_df: int = 96
    norm_tau: float = 1.0
    min_nb_erb_freqs: int = 2
    df_order: int = 5
    df_lookahead: int = 2
    conv_lookahead: int = 2
    mask_pf: bool = False
    pf_beta: float = 0.02


def _read_bundle_members(bundle_path: Path) -> tuple[DeepFilterParams, dict[str, bytes]]:
    needed = ("config.ini", "enc.onnx", "erb_dec.onnx", "df_dec.onnx")
    blobs: dict[str, bytes] = {}
    archive_path = bundle_path
    if bundle_path.is_dir():
        for name in needed:
            candidate = bundle_path / name
            if candidate.is_file():
                blobs[name] = candidate.read_bytes()
        if len(blobs) < len(needed):
            tar_candidate = bundle_path / "DeepFilterNet3_onnx.tar.gz"
            if tar_candidate.is_file():
                archive_path = tar_candidate
    if not archive_path.is_dir() and len(blobs) < len(needed) and archive_path.is_file():
        with tarfile.open(archive_path, mode="r:gz", encoding="utf-8") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                basename = Path(member.name).name
                if basename in needed:
                    extracted = archive.extractfile(member)
                    if extracted is not None:
                        blobs[basename] = extracted.read()
    missing = [name for name in needed if name not in blobs]
    if missing:
        raise FileNotFoundError(
            f"DeepFilterNet3 bundle at {bundle_path} is missing: {', '.join(missing)}"
        )

    parser = configparser.ConfigParser()
    parser.read_string(blobs["config.ini"].decode("utf-8"))
    df = parser["df"]
    net = parser["deepfilternet"]
    params = DeepFilterParams(
        sr=int(df.get("sr", "48000")),
        fft_size=int(df.get("fft_size", "960")),
        hop_size=int(df.get("hop_size", "480")),
        nb_erb=int(df.get("nb_erb", "32")),
        nb_df=int(df.get("nb_df", "96")),
        norm_tau=float(df.get("norm_tau", "1")),
        min_nb_erb_freqs=int(df.get("min_nb_erb_freqs", "2")),
        df_order=int(df.get("df_order", "5")),
        df_lookahead=int(df.get("df_lookahead", "2")),
        conv_lookahead=int(net.get("conv_lookahead", "2")),
        mask_pf=net.getboolean("mask_pf", fallback=False),
        pf_beta=float(net.get("pf_beta", "0.02")),
    )
    return params, blobs


def _vorbis_window(fft_size: int) -> np.ndarray:
    half = fft_size // 2
    idx = np.arange(fft_size, dtype=np.float64)
    sin_term = np.sin(0.5 * np.pi * (idx + 0.5) / half)
    return np.sin(0.5 * np.pi * sin_term * sin_term).astype(np.float32)


def _erb_filterbank(sr: int, fft_size: int, nb_bands: int, min_nb_freqs: int) -> list[int]:
    def freq2erb(freq_hz: float) -> float:
        return 9.265 * math.log1p(freq_hz / (24.7 * 9.265))

    def erb2freq(erb: float) -> float:
        return 24.7 * 9.265 * (math.exp(erb / 9.265) - 1.0)

    nyquist = sr // 2
    freq_width = sr / fft_size
    erb_low = freq2erb(0.0)
    erb_high = freq2erb(float(nyquist))
    step = (erb_high - erb_low) / nb_bands
    widths = [0] * nb_bands
    prev_freq = 0
    freq_over = 0
    for index in range(1, nb_bands + 1):
        freq = erb2freq(erb_low + index * step)
        fb = int(round(freq / freq_width))
        nb_freqs = fb - prev_freq - freq_over
        if nb_freqs < min_nb_freqs:
            freq_over = min_nb_freqs - nb_freqs
            nb_freqs = min_nb_freqs
        else:
            freq_over = 0
        widths[index - 1] = nb_freqs
        prev_freq = fb
    widths[nb_bands - 1] += 1
    too_large = sum(widths) - (fft_size // 2 + 1)
    if too_large > 0:
        widths[nb_bands - 1] -= too_large
    return widths


def _calc_norm_alpha(sr: int, hop_size: int, tau: float) -> float:
    dt = hop_size / sr
    alpha = math.exp(-dt / tau)
    rounded = 1.0
    precision = 3
    while rounded >= 1.0:
        scale = 10**precision
        rounded = round(alpha * scale) / scale
        precision += 1
    return rounded


def _import_onnxruntime():
    try:
        import onnxruntime as ort
    except ImportError as error:
        raise RuntimeError(
            "Audio cleanup is not available in this build of LocalSR (ONNX Runtime is missing)."
        ) from error
    return ort


class _ChunkedAudioDenoiser:
    """Shared 8 s chunking, overlap-crossfade, and per-channel driver at 48 kHz."""

    sample_rate: int = DF3_SAMPLE_RATE

    def _denoise_window(
        self, audio: np.ndarray, *, cancel_event: threading.Event | None = None
    ) -> np.ndarray:
        raise NotImplementedError

    def denoise_mono(
        self,
        samples: np.ndarray,
        *,
        cancel_event: threading.Event | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> np.ndarray:
        """Denoise a 1D float32 mono buffer at 48 kHz in overlapping chunks."""
        total = len(samples)
        if total == 0:
            return samples.astype(np.float32, copy=True)

        step = int(_CHUNK_SECONDS * self.sample_rate)
        left_ctx = int(_LEFT_OVERLAP_SECONDS * self.sample_rate)
        right_ctx = int(_RIGHT_OVERLAP_SECONDS * self.sample_rate)
        xfade = _CROSSFADE_SAMPLES
        if total <= step + right_ctx:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            out = self._denoise_window(samples, cancel_event=cancel_event)
            if progress_cb is not None:
                progress_cb(total, total)
            return out

        out = np.empty(total, dtype=np.float32)
        pos = 0
        fade_in = np.linspace(0.0, 1.0, xfade, dtype=np.float32)
        fade_out = 1.0 - fade_in
        prev_tail: np.ndarray | None = None

        while pos < total:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            win_start = max(0, pos - left_ctx)
            win_end = min(total, pos + step + right_ctx)
            enhanced = self._denoise_window(samples[win_start:win_end], cancel_event=cancel_event)
            local_start = pos - win_start
            emit_len = min(step, total - pos)
            valid = enhanced[local_start : local_start + emit_len]

            if prev_tail is not None:
                overlap = min(len(prev_tail), len(valid))
                valid[:overlap] = (
                    prev_tail[:overlap] * fade_out[:overlap] + valid[:overlap] * fade_in[:overlap]
                )

            is_last = pos + emit_len >= total
            if not is_last and emit_len > xfade:
                keep_len = emit_len - xfade
                out[pos : pos + keep_len] = valid[:keep_len]
                prev_tail = valid[keep_len:].copy()
                pos += keep_len
            else:
                out[pos : pos + emit_len] = valid
                prev_tail = None
                pos += emit_len

            if progress_cb is not None:
                progress_cb(pos, total)

        return out

    def denoise_channels(
        self,
        channels: np.ndarray,
        *,
        cancel_event: threading.Event | None = None,
        progress_cb: Callable[[int, int], None] | None = None,
    ) -> np.ndarray:
        """Denoise ``(C, T)`` float32 audio at 48 kHz, processing each channel cleanly."""
        if channels.ndim != 2:
            raise ValueError("Expected (channels, samples) float32 array.")
        n_channels, n_samples = channels.shape
        out = np.empty_like(channels, dtype=np.float32)
        total_work = max(1, n_channels * n_samples)
        for ch_idx in range(n_channels):

            def _report(done: int, _total: int, offset: int = ch_idx * n_samples) -> None:
                if progress_cb is not None:
                    progress_cb(offset + done, total_work)

            out[ch_idx] = self.denoise_mono(
                channels[ch_idx], cancel_event=cancel_event, progress_cb=_report
            )
        return out


class DeepFilterNet3Denoiser(_ChunkedAudioDenoiser):
    """CPU ONNX Runtime runner for DeepFilterNet3."""

    def __init__(self, bundle_path: str | Path) -> None:
        self.bundle_path = Path(bundle_path)
        ort = _import_onnxruntime()
        self.params, blobs = _read_bundle_members(self.bundle_path)
        self.sample_rate = self.params.sr
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        self._enc = ort.InferenceSession(
            blobs["enc.onnx"], sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._erb_dec = ort.InferenceSession(
            blobs["erb_dec.onnx"], sess_options=opts, providers=["CPUExecutionProvider"]
        )
        self._df_dec = ort.InferenceSession(
            blobs["df_dec.onnx"], sess_options=opts, providers=["CPUExecutionProvider"]
        )
        p = self.params
        self._window = _vorbis_window(p.fft_size)
        self._wnorm = np.float32(1.0 / (p.fft_size**2 / (2.0 * p.hop_size)))
        self._alpha = np.float32(_calc_norm_alpha(p.sr, p.hop_size, p.norm_tau))
        widths = _erb_filterbank(p.sr, p.fft_size, p.nb_erb, p.min_nb_erb_freqs)
        n_freqs = p.fft_size // 2 + 1
        erb_mat = np.zeros((p.nb_erb, n_freqs), dtype=np.float32)
        offset = 0
        for band, width in enumerate(widths):
            erb_mat[band, offset : offset + width] = 1.0 / width
            offset += width
        self._erb_mat = erb_mat
        self._erb_inv = (erb_mat > 0).astype(np.float32)
        self._mean_init = np.linspace(-60.0, -90.0, p.nb_erb, dtype=np.float32)
        self._unit_init = np.linspace(0.001, 0.0001, p.nb_df, dtype=np.float32)

    def _denoise_window(
        self, audio: np.ndarray, *, cancel_event: threading.Event | None = None
    ) -> np.ndarray:
        """Denoise one contiguous 1D float32 array at 48 kHz, returning the same length."""
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        n = len(audio)
        if n == 0:
            return audio.copy()
        p = self.params
        fft_size = p.fft_size
        hop = p.hop_size
        rem = (-n) % hop
        padded = np.pad(audio.astype(np.float32, copy=False), (0, fft_size + rem))
        n_frames = len(padded) // hop

        frames_in = np.concatenate([np.zeros(fft_size - hop, dtype=np.float32), padded])
        stft_frames = np.lib.stride_tricks.sliding_window_view(frames_in, fft_size)[::hop][
            :n_frames
        ]
        spec = (np.fft.rfft(stft_frames * self._window, axis=-1) * self._wnorm).astype(np.complex64)

        alpha = self._alpha
        one_minus_alpha = np.float32(1.0) - alpha
        power = spec.real**2 + spec.imag**2
        erb_db = 10.0 * np.log10(power @ self._erb_mat.T + 1e-10)
        mean_state = self._mean_init.copy()
        feat_erb = np.empty_like(erb_db)
        for frame_idx in range(n_frames):
            mean_state = erb_db[frame_idx] * one_minus_alpha + mean_state * alpha
            feat_erb[frame_idx] = (erb_db[frame_idx] - mean_state) / 40.0

        spec_df = spec[:, : p.nb_df]
        spec_abs = np.abs(spec_df)
        unit_state = self._unit_init.copy()
        feat_spec_c = np.empty_like(spec_df)
        for frame_idx in range(n_frames):
            unit_state = spec_abs[frame_idx] * one_minus_alpha + unit_state * alpha
            feat_spec_c[frame_idx] = spec_df[frame_idx] / np.sqrt(unit_state)

        feat_erb_in = np.zeros((1, 1, n_frames, p.nb_erb), dtype=np.float32)
        feat_spec_in = np.zeros((1, 2, n_frames, p.nb_df), dtype=np.float32)
        lookahead = p.conv_lookahead
        if n_frames > lookahead:
            keep = n_frames - lookahead
            feat_erb_in[0, 0, :keep] = feat_erb[lookahead:]
            feat_spec_in[0, 0, :keep] = feat_spec_c[lookahead:].real
            feat_spec_in[0, 1, :keep] = feat_spec_c[lookahead:].imag
        elif lookahead == 0:
            feat_erb_in[0, 0] = feat_erb
            feat_spec_in[0, 0] = feat_spec_c.real
            feat_spec_in[0, 1] = feat_spec_c.imag

        e0, e1, e2, e3, emb, c0, _lsnr = self._enc.run(
            None, {"feat_erb": feat_erb_in, "feat_spec": feat_spec_in}
        )
        (mask,) = self._erb_dec.run(None, {"emb": emb, "e3": e3, "e2": e2, "e1": e1, "e0": e0})
        coefs, _ = self._df_dec.run(None, {"emb": emb, "c0": c0})

        mask_full = mask[0, 0] @ self._erb_inv
        spec_m = spec * mask_full

        coefs_r = coefs[0].reshape(n_frames, p.nb_df, p.df_order, 2)
        coefs_c = coefs_r[..., 0] + 1j * coefs_r[..., 1]
        pad_left = p.df_order - 1 - p.df_lookahead
        pad_right = p.df_lookahead
        spec_padded = np.pad(spec_df, ((pad_left, pad_right), (0, 0)))
        spec_df_out = np.zeros((n_frames, p.nb_df), dtype=np.complex64)
        for lag in range(p.df_order):
            spec_df_out += spec_padded[lag : lag + n_frames] * coefs_c[:, :, lag]

        spec_e = spec_m.copy()
        spec_e[:, : p.nb_df] = spec_df_out

        if p.mask_pf:
            eps = 1e-12
            gain = np.clip(np.abs(spec_e) / (np.abs(spec) + eps), eps, 1.0)
            gain_sin = np.maximum(gain * np.sin(np.pi * gain / 2.0), eps)
            pf = (1.0 + p.pf_beta) / (1.0 + p.pf_beta * (gain / gain_sin) ** 2)
            spec_e = spec_e * pf

        time_frames = np.fft.irfft(spec_e, n=fft_size, axis=-1).astype(np.float32) * (
            fft_size * self._window
        )
        out = np.zeros(n_frames * hop + (fft_size - hop), dtype=np.float32)
        for frame_idx in range(n_frames):
            start = frame_idx * hop
            out[start : start + fft_size] += time_frames[frame_idx]
        delay = fft_size - hop
        return np.clip(out[delay : delay + n], -1.0, 1.0)


def _resolve_onnx_model_file(bundle_path: Path) -> Path:
    if bundle_path.is_file():
        return bundle_path
    if bundle_path.is_dir():
        candidates = sorted(p for p in bundle_path.glob("*.onnx") if p.is_file())
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            raise ValueError(f"Expected one ONNX file in {bundle_path}, found {len(candidates)}.")
    raise FileNotFoundError(f"DPDFNet ONNX model not found at {bundle_path}.")


class DPDFNetDenoiser(_ChunkedAudioDenoiser):
    """CPU ONNX Runtime runner for streaming DPDFNet models.

    STFT / ISTFT and state initialization follow upstream ``ceva-ip/DPDFNet``
    (commit ``9bd9844a227bb6aa57e55588d8d0e961fcff1c46``:
    ``onnx_model/infer_dpdfnet_onnx.py`` and
    ``package/src/dpdfnet/{audio,onnx_backend}.py``):
    - Vorbis window with ``win_len = (freq_bins - 1) * 2`` (960 at 48 kHz) and
      ``hop_size = win_len // 2`` (480, 50% overlap, COLA).
    - Centered reflect-padded STFT (``center=True, pad_mode="reflect"``) and
      unnormalized ``rfft`` stacked as ``[1, 1, freq_bins, 2]`` float32.
    - Frame-by-frame streaming ``state_in -> state_out`` initialized from
      ``custom_metadata_map`` (``erb_norm_init`` and ``spec_norm_init``).
    - Centered overlap-add ISTFT shifted by ``win_len * 2`` (4 hops = 1920
      samples) for the model's causal lookahead delay.
    """

    def __init__(self, bundle_path: str | Path) -> None:
        self.bundle_path = Path(bundle_path)
        ort = _import_onnxruntime()
        model_path = _resolve_onnx_model_file(self.bundle_path)

        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        opts.intra_op_num_threads = 1
        opts.inter_op_num_threads = 1
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        self._session = ort.InferenceSession(
            str(model_path), sess_options=opts, providers=["CPUExecutionProvider"]
        )

        inputs = self._session.get_inputs()
        outputs = self._session.get_outputs()
        if len(inputs) < 2 or len(outputs) < 2:
            raise ValueError(
                f"Expected streaming ONNX model with 2 inputs and 2 outputs, got {len(inputs)}/{len(outputs)}."
            )
        self._in_spec_name = inputs[0].name
        self._in_state_name = inputs[1].name
        self._out_spec_name = outputs[0].name
        self._out_state_name = outputs[1].name

        spec_shape = inputs[0].shape
        freq_bins = spec_shape[-2] if len(spec_shape) >= 2 else None
        if not isinstance(freq_bins, int) or freq_bins <= 1:
            raise ValueError(f"Unsupported DPDFNet spectrum input shape: {spec_shape!r}")
        self._freq_bins = freq_bins
        self._win_len = (freq_bins - 1) * 2
        self._hop_size = self._win_len // 2
        self._window = _vorbis_window(self._win_len)
        self._window_sq = self._window * self._window

        meta = self._session.get_modelmeta().custom_metadata_map
        self.sample_rate = int(meta.get("sample_rate") or DF3_SAMPLE_RATE)
        state_shape = inputs[1].shape
        state_dim = (
            int(meta["state_size"])
            if "state_size" in meta
            else (int(state_shape[0]) if state_shape and isinstance(state_shape[0], int) else 0)
        )
        if state_dim <= 0:
            raise ValueError(f"Unsupported DPDFNet state input shape: {state_shape!r}")
        init_state = np.zeros(state_dim, dtype=np.float32)
        if "erb_norm_state_size" in meta and "erb_norm_init" in meta:
            erb_size = int(meta["erb_norm_state_size"])
            erb_init = np.fromstring(meta["erb_norm_init"], sep=",", dtype=np.float32)
            init_state[:erb_size] = erb_init[:erb_size]
            if "spec_norm_state_size" in meta and "spec_norm_init" in meta:
                spec_size = int(meta["spec_norm_state_size"])
                spec_init = np.fromstring(meta["spec_norm_init"], sep=",", dtype=np.float32)
                init_state[erb_size : erb_size + spec_size] = spec_init[:spec_size]
        self._init_state = np.ascontiguousarray(init_state)

    _ONSET_WARMUP_FRAMES = 50
    _ONSET_MIN_SILENT_FRAMES = 15
    _ONSET_SILENCE_MIN_RMS = 1e-3
    _ONSET_SILENCE_MAX_RMS = 5e-3
    _ONSET_SILENCE_REL = 0.03

    def _warm_onset_state(
        self,
        spec_ri: np.ndarray,
        onset_idx: int,
        lookahead_hops: int,
        io_outputs: list[str],
        cancel_event: threading.Event | None,
    ) -> np.ndarray:
        """Prime streaming state on upcoming audio, then flush the causal lookahead delay."""
        end_idx = min(len(spec_ri), onset_idx + self._ONSET_WARMUP_FRAMES)
        state = self._init_state.copy()
        for step, idx in enumerate(range(onset_idx, end_idx)):
            if (step & 31) == 0 and cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            frame_in = np.ascontiguousarray(spec_ri[idx][None, None, :, :])
            _, state = self._session.run(
                io_outputs, {self._in_spec_name: frame_in, self._in_state_name: state}
            )
        for idx in range(onset_idx, onset_idx + lookahead_hops):
            frame_in = np.ascontiguousarray(spec_ri[idx][None, None, :, :])
            _, state = self._session.run(
                io_outputs, {self._in_spec_name: frame_in, self._in_state_name: state}
            )
        return state

    def _denoise_window(
        self, audio: np.ndarray, *, cancel_event: threading.Event | None = None
    ) -> np.ndarray:
        """Denoise one contiguous 1D float32 array at 48 kHz, returning the same length."""
        n = len(audio)
        if n == 0:
            return audio.copy()

        win_len = self._win_len
        hop = self._hop_size
        lookahead_hops = (win_len * 2) // hop
        # Pad 4 hops (win_len * 2) at the tail so the 4-hop alignment shift yields all n samples.
        padded = np.pad(audio.astype(np.float32, copy=False), (0, win_len * 2), mode="constant")
        centered = np.pad(padded, hop, mode="reflect")
        n_frames = 1 + (len(centered) - win_len) // hop
        frames = np.lib.stride_tricks.sliding_window_view(centered, win_len)[::hop][:n_frames]
        spec = np.fft.rfft(frames * self._window, n=win_len, axis=-1)
        spec_ri = np.stack([spec.real, spec.imag], axis=-1).astype(np.float32)

        # Warm the recurrent/norm state before speech that starts at 0 s or after silence,
        # swapping right before the onset's delayed output frame so preceding silence stays clean.
        frame_rms = np.sqrt(np.mean(frames**2, axis=-1) + 1e-12)
        p95 = float(np.percentile(frame_rms, 95)) if n_frames else 0.0
        sil_thresh = min(
            self._ONSET_SILENCE_MAX_RMS,
            max(self._ONSET_SILENCE_MIN_RMS, self._ONSET_SILENCE_REL * p95),
        )
        swap_points: dict[int, int] = {}
        silent_run = self._ONSET_MIN_SILENT_FRAMES
        for idx in range(n_frames):
            if frame_rms[idx] < sil_thresh:
                silent_run += 1
            else:
                if silent_run >= self._ONSET_MIN_SILENT_FRAMES and idx + lookahead_hops < n_frames:
                    swap_points[idx + lookahead_hops] = idx
                silent_run = 0

        state = self._init_state.copy()
        spec_e = np.empty((n_frames, self._freq_bins, 2), dtype=np.float32)
        io_outputs = [self._out_spec_name, self._out_state_name]
        for frame_idx in range(n_frames):
            if (frame_idx & 31) == 0 and cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            if frame_idx in swap_points:
                state = self._warm_onset_state(
                    spec_ri, swap_points[frame_idx], lookahead_hops, io_outputs, cancel_event
                )
            frame_in = np.ascontiguousarray(spec_ri[frame_idx][None, None, :, :])
            spec_e_t, state = self._session.run(
                io_outputs,
                {self._in_spec_name: frame_in, self._in_state_name: state},
            )
            spec_e[frame_idx] = spec_e_t[0, 0]

        spec_c = (spec_e[..., 0] + 1j * spec_e[..., 1]).astype(np.complex64, copy=False)
        time_frames = np.fft.irfft(spec_c, n=win_len, axis=-1).astype(np.float32) * self._window
        out_full = np.zeros(win_len + hop * (n_frames - 1), dtype=np.float32)
        window_sum_sq = np.zeros_like(out_full)
        for frame_idx in range(n_frames):
            start = frame_idx * hop
            out_full[start : start + win_len] += time_frames[frame_idx]
            window_sum_sq[start : start + win_len] += self._window_sq
        nonzero = window_sum_sq > np.finfo(np.float32).tiny
        out_full[nonzero] /= window_sum_sq[nonzero]

        # Undo center=True (trim hop on each end) and 4-hop lookahead delay (win_len * 2).
        trimmed = out_full[hop:-hop]
        shifted = trimmed[win_len * 2 : win_len * 2 + n]
        if len(shifted) < n:
            shifted = np.pad(shifted, (0, n - len(shifted)), mode="constant")
        return np.clip(shifted, -1.0, 1.0)


AUDIO_DENOISER_FACTORIES: dict[str, Callable[[Path], AudioDenoiser]] = {
    "deepfilternet3": DeepFilterNet3Denoiser,
    "dpdfnet": DPDFNetDenoiser,
}


def load_denoiser(
    engine_kind: str,
    bundle_path: str | Path,
    *,
    filenames: Sequence[str] = (),
) -> AudioDenoiser:
    """Instantiate the audio denoiser registered for ``engine_kind``."""
    factory = AUDIO_DENOISER_FACTORIES.get(engine_kind)
    if factory is None:
        raise ValueError(f"Unsupported audio cleanup engine: {engine_kind!r}.")
    target = Path(bundle_path)
    if target.is_dir() and len(filenames) == 1:
        candidate = target / filenames[0]
        if candidate.is_file():
            target = candidate
    return factory(target)


def _encode_pcm_stream(
    output_stream,
    output_container,
    resampler: av.AudioResampler,
    samples_48k: np.ndarray,
    layout_name: str,
    next_pts_48k: int,
    initial_pts_orig: int,
    written_orig_samples: int,
    orig_rate: int,
) -> tuple[int, int]:
    """Resample a 48 kHz ``(C, T)`` chunk back to ``orig_rate`` and mux as FLAC."""
    if samples_48k.shape[1] > 0:
        frame = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(samples_48k, dtype=np.float32),
            format="fltp",
            layout=layout_name,
        )
        frame.sample_rate = DF3_SAMPLE_RATE
        frame.time_base = Fraction(1, DF3_SAMPLE_RATE)
        frame.pts = next_pts_48k
        next_pts_48k += samples_48k.shape[1]
        for converted in resampler.resample(frame):
            converted.pts = initial_pts_orig + written_orig_samples
            converted.time_base = Fraction(1, orig_rate)
            written_orig_samples += converted.samples
            for packet in output_stream.encode(converted):
                output_container.mux(packet)
    return next_pts_48k, written_orig_samples


def _denoise_one_stream(
    src,
    stream,
    out,
    denoiser: AudioDenoiser,
    *,
    stream_idx: int,
    est_samples_per_stream: int,
    total_est_work: int,
    cancel_event: threading.Event | None,
    progress_cb: Callable[[int, int], None] | None,
) -> None:
    """Decode, denoise at 48 kHz in overlapping chunks, resample back, and encode one stream."""
    step = int(_CHUNK_SECONDS * DF3_SAMPLE_RATE)
    left_ctx = int(_LEFT_OVERLAP_SECONDS * DF3_SAMPLE_RATE)
    right_ctx = int(_RIGHT_OVERLAP_SECONDS * DF3_SAMPLE_RATE)
    xfade = _CROSSFADE_SAMPLES
    fade_in = np.linspace(0.0, 1.0, xfade, dtype=np.float32)
    fade_out = 1.0 - fade_in

    orig_rate = int(stream.rate or stream.codec_context.sample_rate or 48000)
    channels = int(stream.codec_context.channels or 1)
    layout_name = {1: "mono", 2: "stereo"}.get(channels, stream.codec_context.layout.name)
    out_stream = out.add_stream("flac", rate=orig_rate)
    out_stream.codec_context.layout = layout_name
    out_stream.metadata.update(stream.metadata)

    to_fltp: av.AudioResampler | None = None
    to_fltp_input = None
    to_48k: av.AudioResampler | None = None
    to_48k_in_rate: int | None = None
    to_orig = av.AudioResampler(format="s16", layout=layout_name, rate=orig_rate)

    initial_pts_orig: int | None = None
    expected_time: Fraction | None = None
    pushed_48k_in_samples = 0
    buf: np.ndarray | None = None
    ctx_len = 0
    prev_tail: np.ndarray | None = None
    next_pts_48k = 0
    written_orig = 0
    processed_stream_samples = 0

    def flush_chunk(final: bool) -> None:
        nonlocal buf, ctx_len, prev_tail, next_pts_48k, written_orig, processed_stream_samples
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if buf is None or buf.shape[1] == 0:
            return
        avail = buf.shape[1] - ctx_len
        if avail <= 0:
            return
        if final:
            window = buf
            emit_len = avail
        else:
            if avail < step + right_ctx:
                return
            window = buf[:, : ctx_len + step + right_ctx]
            emit_len = step

        def _chunk_prog(done: int, total: int) -> None:
            if progress_cb is not None:
                frac = done / max(1, total)
                cur = (
                    stream_idx * est_samples_per_stream
                    + processed_stream_samples
                    + int(frac * emit_len)
                )
                progress_cb(min(cur, total_est_work), max(total_est_work, cur + 1))

        enhanced = denoiser.denoise_channels(
            window, cancel_event=cancel_event, progress_cb=_chunk_prog
        )
        valid = enhanced[:, ctx_len : ctx_len + emit_len].copy()

        if prev_tail is not None:
            overlap = min(prev_tail.shape[1], valid.shape[1])
            valid[:, :overlap] = (
                prev_tail[:, :overlap] * fade_out[:overlap] + valid[:, :overlap] * fade_in[:overlap]
            )

        if not final and emit_len > xfade:
            keep_len = emit_len - xfade
            to_write = valid[:, :keep_len]
            prev_tail = valid[:, keep_len:].copy()
            new_start = ctx_len + keep_len
            retain_from = max(0, new_start - left_ctx)
            ctx_len = new_start - retain_from
            buf = buf[:, retain_from:].copy()
        else:
            to_write = valid
            keep_len = emit_len
            prev_tail = None
            buf = None
            ctx_len = 0

        next_pts_48k, written_orig = _encode_pcm_stream(
            out_stream,
            out,
            to_orig,
            to_write,
            layout_name,
            next_pts_48k,
            initial_pts_orig or 0,
            written_orig,
            orig_rate,
        )
        processed_stream_samples += keep_len
        if progress_cb is not None:
            cur = stream_idx * est_samples_per_stream + processed_stream_samples
            progress_cb(min(cur, total_est_work), max(total_est_work, cur))

    def push_samples_48k(chunk: np.ndarray) -> None:
        nonlocal buf
        if chunk.shape[1] <= 0:
            return
        buf = chunk.copy() if buf is None else np.concatenate([buf, chunk], axis=1)
        while buf is not None and buf.shape[1] - ctx_len >= step + right_ctx:
            flush_chunk(final=False)

    def push_resampled(converted_frames) -> None:
        parts = [
            frame.to_ndarray().astype(np.float32, copy=False)
            for frame in converted_frames
            if frame.samples > 0
        ]
        if not parts:
            return
        push_samples_48k(parts[0] if len(parts) == 1 else np.concatenate(parts, axis=1))

    def push_input_samples(pcm: np.ndarray, sample_rate: int) -> None:
        nonlocal to_48k, to_48k_in_rate, pushed_48k_in_samples
        if pcm.shape[1] <= 0:
            return
        if sample_rate == DF3_SAMPLE_RATE:
            if to_48k is not None:
                push_resampled(to_48k.resample(None))
                to_48k = None
                to_48k_in_rate = None
            push_samples_48k(pcm)
            return
        if to_48k is None or to_48k_in_rate != sample_rate:
            if to_48k is not None:
                push_resampled(to_48k.resample(None))
            to_48k = av.AudioResampler(format="fltp", layout=layout_name, rate=DF3_SAMPLE_RATE)
            to_48k_in_rate = sample_rate
            pushed_48k_in_samples = 0
        in_frame = av.AudioFrame.from_ndarray(
            np.ascontiguousarray(pcm, dtype=np.float32),
            format="fltp",
            layout=layout_name,
        )
        in_frame.sample_rate = sample_rate
        in_frame.time_base = Fraction(1, sample_rate)
        in_frame.pts = pushed_48k_in_samples
        pushed_48k_in_samples += pcm.shape[1]
        push_resampled(to_48k.resample(in_frame))

    def push_silence(sample_count: int, sample_rate: int) -> None:
        if sample_count <= 0:
            return
        chunk_cap = max(1, min(sample_rate, DF3_SAMPLE_RATE))
        zeros = np.zeros((channels, min(sample_count, chunk_cap)), dtype=np.float32)
        remaining = sample_count
        while remaining > 0:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("video job cancelled")
            piece = min(remaining, zeros.shape[1])
            push_input_samples(zeros[:, :piece], sample_rate)
            remaining -= piece

    for frame in src.decode(stream):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("video job cancelled")
        if frame.samples <= 0:
            continue
        frame_rate = int(frame.sample_rate or orig_rate)
        trim_samples = 0

        if expected_time is None:
            if frame.pts is not None and frame.time_base is not None:
                initial_pts_orig = round(frame.pts * frame.time_base * orig_rate)
                expected_time = Fraction(initial_pts_orig, orig_rate)
            else:
                initial_pts_orig = 0
                expected_time = Fraction(0)
        elif frame.pts is not None and frame.time_base is not None:
            frame_time = frame.pts * frame.time_base
            delta_time = frame_time - expected_time
            tol_time = max(
                frame.time_base * 2,
                Fraction(2, orig_rate),
                Fraction(2, frame_rate),
            )
            if delta_time > tol_time:
                gap_samples = round(delta_time * frame_rate)
                if gap_samples > 0:
                    push_silence(gap_samples, frame_rate)
                    expected_time += Fraction(gap_samples, frame_rate)
            elif delta_time < -tol_time:
                trim_samples = round((-delta_time) * frame_rate)
                if trim_samples >= frame.samples:
                    continue

        input_format = (frame.sample_rate, frame.format.name, frame.layout)
        if to_fltp is None or to_fltp_input != input_format:
            # PyAV binds a resampler to its first input format, layout and rate.
            # This stage retains the input rate, so it has no rate-conversion tail.
            to_fltp = av.AudioResampler(format="fltp", layout=layout_name)
            to_fltp_input = input_format
        parts = [
            converted.to_ndarray().astype(np.float32, copy=False)
            for converted in to_fltp.resample(frame)
            if converted.samples > 0
        ]
        if not parts:
            continue
        pcm = parts[0] if len(parts) == 1 else np.concatenate(parts, axis=1)
        if trim_samples > 0:
            if trim_samples >= pcm.shape[1]:
                continue
            pcm = pcm[:, trim_samples:]
        push_input_samples(pcm, frame_rate)
        expected_time += Fraction(pcm.shape[1], frame_rate)

    if to_48k is not None:
        push_resampled(to_48k.resample(None))
    flush_chunk(final=True)

    for converted in to_orig.resample(None):
        converted.pts = (initial_pts_orig or 0) + written_orig
        converted.time_base = Fraction(1, orig_rate)
        written_orig += converted.samples
        for packet in out_stream.encode(converted):
            out.mux(packet)
    for packet in out_stream.encode(None):
        out.mux(packet)


def _interleave_audio_tracks(track_paths: Sequence[Path], destination: Path) -> None:
    """Mux single-track FLAC MKVs into one MKV with all streams declared upfront and interleaved."""
    with ExitStack() as stack:
        inputs = [
            stack.enter_context(av.open(str(path), options={"protocol_whitelist": "file"}))
            for path in track_paths
        ]
        with av.open(str(destination), mode="w", format="matroska") as out:
            iterators = []
            out_streams = []
            for container in inputs:
                in_stream = container.streams.audio[0]
                out_stream = out.add_stream_from_template(in_stream)
                out_stream.metadata.update(in_stream.metadata)
                out_streams.append(out_stream)
                iterators.append((pkt for pkt in container.demux(in_stream) if pkt.dts is not None))
            heap: list[tuple[float, int, int, av.Packet]] = []
            seq = 0
            for idx, it in enumerate(iterators):
                pkt = next(it, None)
                if pkt is not None:
                    ts = float(pkt.dts * pkt.time_base) if pkt.time_base else 0.0
                    heapq.heappush(heap, (ts, idx, seq, pkt))
                    seq += 1
            while heap:
                _, idx, _, pkt = heapq.heappop(heap)
                pkt.stream = out_streams[idx]
                out.mux(pkt)
                nxt = next(iterators[idx], None)
                if nxt is not None:
                    ts = float(nxt.dts * nxt.time_base) if nxt.time_base else 0.0
                    heapq.heappush(heap, (ts, idx, seq, nxt))
                    seq += 1


def denoise_video_audio(
    source_path: str | Path,
    output_path: str | Path,
    denoiser: AudioDenoiser,
    *,
    cancel_event: threading.Event | None = None,
    progress_cb: Callable[[int, int], None] | None = None,
) -> bool:
    """Decode, denoise at 48 kHz in overlapping chunks, and write lossless FLAC MKV.

    Returns ``True`` if at least one decodable audio track was processed, or
    ``False`` when the source contains no audio stream.
    """
    source = Path(source_path)
    destination = Path(output_path)

    with av.open(str(source), options={"protocol_whitelist": "file"}) as src:
        audio_streams = [
            stream
            for stream in src.streams
            if stream.type == "audio" and stream.codec_context is not None
        ]
        if not audio_streams:
            return False

        duration_s = float(src.duration) / 1_000_000.0 if src.duration else 0.0
        est_samples_per_stream = max(1, int(round(duration_s * DF3_SAMPLE_RATE)))
        total_est_work = max(1, len(audio_streams) * est_samples_per_stream)

        temp_out = owned_temporary(destination.parent, "audio-denoise")
        track_temps: list[Path] = []
        completed = False
        try:
            if len(audio_streams) == 1:
                with av.open(str(temp_out), mode="w", format="matroska") as out:
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    _denoise_one_stream(
                        src,
                        audio_streams[0],
                        out,
                        denoiser,
                        stream_idx=0,
                        est_samples_per_stream=est_samples_per_stream,
                        total_est_work=total_est_work,
                        cancel_event=cancel_event,
                        progress_cb=progress_cb,
                    )
            else:
                # Matroska requires every stream to be added before the first packet is muxed;
                # encode each track separately and merge-interleave packets in timestamp order.
                for stream_idx, stream in enumerate(audio_streams):
                    if cancel_event is not None and cancel_event.is_set():
                        raise InterruptedError("video job cancelled")
                    if stream_idx > 0:
                        src.seek(0)
                    track_temp = owned_temporary(
                        destination.parent, f"audio-denoise-track-{stream_idx}"
                    )
                    track_temps.append(track_temp)
                    with av.open(str(track_temp), mode="w", format="matroska") as track_out:
                        _denoise_one_stream(
                            src,
                            stream,
                            track_out,
                            denoiser,
                            stream_idx=stream_idx,
                            est_samples_per_stream=est_samples_per_stream,
                            total_est_work=total_est_work,
                            cancel_event=cancel_event,
                            progress_cb=progress_cb,
                        )
                _interleave_audio_tracks(track_temps, temp_out)

            temp_out.replace(destination)
            completed = True
            return True
        finally:
            for track_temp in track_temps:
                try:
                    track_temp.unlink()
                except FileNotFoundError:
                    pass
            if not completed:
                try:
                    temp_out.unlink()
                except FileNotFoundError:
                    pass


@contextmanager
def cleaned_audio_source(
    source_path: str,
    *,
    enabled: bool,
    bundle_dir: str | None = None,
    engine_kind: str = "deepfilternet3",
    denoiser: AudioDenoiser | None = None,
    temporary_directory: str | None = None,
    output_video_path: str | None = None,
    cancel_event: threading.Event | None = None,
    stage_cb: Callable[[str], None] | None = None,
    progress_cb: Callable[[int, int, float, float | None], None] | None = None,
    started_at: float | None = None,
) -> Iterator[tuple[str, bool]]:
    """Denoise ``source_path``'s audio into a temporary FLAC MKV when ``enabled``."""
    if not enabled:
        yield source_path, False
        return
    if denoiser is None:
        if not bundle_dir:
            raise FileNotFoundError(
                "The audio cleanup model is not downloaded. Download it, or turn Clean up audio off."
            )
        candidate = Path(bundle_dir)
        archive = candidate / "DeepFilterNet3_onnx.tar.gz"
        denoiser = load_denoiser(
            engine_kind,
            archive if engine_kind == "deepfilternet3" and archive.is_file() else candidate,
        )

    if stage_cb is not None:
        stage_cb("audio_denoise")

    base_dir = temporary_directory or (
        str(Path(output_video_path).parent) if output_video_path else None
    )
    scratch = tempfile.mkdtemp(prefix="localsr-audio-", dir=base_dir)
    denoised_path = Path(scratch) / "audio_denoised.mkv"
    origin = started_at if started_at is not None else time.perf_counter()
    remaining_time: RemainingTime | None = None

    def report_progress(done: int, total: int) -> None:
        nonlocal remaining_time
        now = time.perf_counter()
        if remaining_time is None and total > 0:
            remaining_time = RemainingTime(float(total), min_intervals=1, min_seconds=0.2)
        if remaining_time is not None:
            if total > remaining_time.total:
                remaining_time.total = float(total)
            remaining_time.update(now, float(done))
        if progress_cb is not None:
            progress_cb(
                done,
                total,
                now - origin,
                remaining_time.remaining() if remaining_time else None,
            )

    try:
        wrote = denoise_video_audio(
            source_path,
            denoised_path,
            denoiser,
            cancel_event=cancel_event,
            progress_cb=report_progress,
        )
        denoiser = None
        if wrote:
            yield str(denoised_path), True
        else:
            yield source_path, False
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
