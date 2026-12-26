"""Tests for bounded 4K host RAM in video stream stages and codecs."""

from __future__ import annotations

from fractions import Fraction
from types import SimpleNamespace

import numpy as np
import pytest

from localsr.core.sdr_to_hdr import (
    SDR_TO_HDR_CHUNK_PIXELS,
    SdrToHdr,
    hlg_inverse_eotf,
    pq_inverse_eotf,
)
from localsr.core.temporal_denoise import _DenoiseWorkspace, temporal_denoise_frames
from localsr.core.video_chain import (
    StreamFrame,
    _frame_begin_stage,
    build_video_stages,
)
from localsr.core.video_io import TimedVideoFrame
from localsr.core.video_pipeline import VideoJobConfig


def _minimal_chain_ctx(
    *,
    width: int,
    height: int,
    float_frames: bool = False,
    sdr_to_hdr=None,
    skip_primary_sr: bool = True,
    prefetch_depths: list[int] | None = None,
):
    recorded = prefetch_depths if prefetch_depths is not None else []

    def record_prefetch(stream, depth):
        recorded.append(depth)
        return stream

    config = VideoJobConfig(
        video_path="in.mkv",
        model_path="",
        output_video_path="out.mkv",
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=256,
        halo=32,
        safe_memory=False,
        output_scale=1,
        video_codec="ffv1",
        container="mkv",
        video_bit_depth=10 if float_frames else 8,
    )
    return SimpleNamespace(
        config=config,
        engine=None,
        cancel_event=SimpleNamespace(is_set=lambda: False),
        preserve_hdr=False,
        high_depth_sdr=float_frames,
        float_frames=float_frames,
        transfer=16,
        precision_str="fp32",
        fps=30.0,
        interpolation=None,
        before_upscale=False,
        total_frames=1,
        remaining_time=None,
        model_info=None,
        native_scale=1,
        output_scale=1,
        skip_primary_sr=skip_primary_sr,
        use_face_aware=False,
        output_width=width,
        output_height=height,
        job_started_at=0.0,
        colour_index=None,
        has_preprocess_stages=False,
        stage_offsets=[],
        stage_spans=[],
        primary_stage_index=0,
        frame_started_cb=None,
        frame_completed_cb=None,
        enhanced_frame_cb=None,
        progress_cb=None,
        tile_callback=None,
        tile_progress_cb=None,
        warning_callback=None,
        source_frame_cb=None,
        stage_cb=None,
        synthesizer=None,
        keep_partial=False,
        now_fn=lambda: 0.0,
        detect_faces_fn=None,
        process_face_aware_fn=None,
        deflicker_fn=None,
        prefetch_fn=record_prefetch,
        release_after_last_fn=lambda s, *_a: s,
        should_keep_partial_fn=lambda _v: False,
        colour_keyframe_interval=12,
        inference_started_at=None,
        frames_processed=0,
        warned_unstable=set(),
        cached_face_mask=None,
        frames_since_detection=0,
        field_order="progressive",
        sdr_to_hdr=sdr_to_hdr,
        check_cancelled=lambda: None,
        mark_inference_started=lambda: None,
        working_tensor=lambda _item: (_ for _ in ()).throw(
            AssertionError("working_tensor must not be called eagerly when unused")
        ),
    )


def test_frame_begin_stage_does_not_eagerly_allocate_float_tensor():
    """Skip-SR jobs (stabilise, temporal_denoise, sdr_to_hdr, RIFE) must not allocate
    an unused 100 MB float32 tensor per 4K frame in _frame_begin_stage."""
    ctx = _minimal_chain_ctx(width=64, height=48, skip_primary_sr=True)
    stage = _frame_begin_stage(ctx)
    rgb = np.zeros((48, 64, 3), dtype=np.uint8)
    item = StreamFrame(TimedVideoFrame(0, rgb, Fraction(0), Fraction(1, 30), Fraction(1, 30)))
    out = list(stage(iter([item])))
    assert len(out) == 1
    assert out[0].tensor is None


def test_prefetch_depths_are_bounded_for_4k_frames():
    """4K frames (especially float32 HDR/10-bit) must not queue 4 + 2 = 6 full frames."""
    depths_4k_float: list[int] = []
    ctx_4k_float = _minimal_chain_ctx(
        width=3840,
        height=2160,
        float_frames=True,
        sdr_to_hdr=SdrToHdr("pq", 0.5),
        prefetch_depths=depths_4k_float,
    )
    stages = build_video_stages(ctx_4k_float)
    stream = iter(())
    for stage in stages:
        stream = stage(stream)
    assert depths_4k_float == [1, 1], (
        f"Expected bounded [1, 1] prefetch for 4K float, got {depths_4k_float}"
    )

    depths_4k_u8: list[int] = []
    ctx_4k_u8 = _minimal_chain_ctx(
        width=3840,
        height=2160,
        float_frames=False,
        prefetch_depths=depths_4k_u8,
    )
    stages_u8 = build_video_stages(ctx_4k_u8)
    stream_u8 = iter(())
    for stage in stages_u8:
        stream_u8 = stage(stream_u8)
    assert depths_4k_u8 == [2, 1], (
        f"Expected bounded [2, 1] prefetch for 4K uint8, got {depths_4k_u8}"
    )


@pytest.mark.parametrize("transfer", ["pq", "hlg"])
@pytest.mark.parametrize("dtype", [np.uint8, np.float32])
def test_sdr_to_hdr_streams_in_row_chunks_with_identical_output(monkeypatch, transfer, dtype):
    """SdrToHdr.__call__ must chunk large frames to cap peak tensor size while matching
    the full-frame calculation."""
    rng = np.random.default_rng(42)
    h, w = 2048, 2304  # 4,718,592 pixels (> 4,194,304 chunk threshold)
    raw_u8 = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    frame = raw_u8 if dtype == np.uint8 else (raw_u8.astype(np.float32) / 255.0)

    # Full-frame reference via display_light + transfer.
    ref_conv = SdrToHdr(transfer, strength=0.5)
    ref_light = ref_conv.display_light(frame)
    ref_sig = (
        (pq_inverse_eotf(ref_light) if transfer == "pq" else hlg_inverse_eotf(ref_light))
        .clamp(0.0, 1.0)
        .numpy()
    )
    ref_cll = float(ref_light.amax(dim=-1).max())
    ref_fall = float(ref_light.amax(dim=-1).float().mean())

    # Track peak input chunk rows handed to _display_light / display_light.
    seen_rows: list[int] = []
    conv = SdrToHdr(transfer, strength=0.5)
    real_dl = conv.display_light

    def spy_dl(chunk):
        seen_rows.append(chunk.shape[0])
        return real_dl(chunk)

    monkeypatch.setattr(conv, "display_light", spy_dl)
    out = conv(frame)

    assert len(seen_rows) >= 2 and max(seen_rows) < h, (
        f"Expected row chunking, got rows={seen_rows}"
    )
    np.testing.assert_allclose(out, ref_sig, atol=1e-6, rtol=0)
    assert conv.content_light.max_cll == pytest.approx(ref_cll, rel=1e-6)
    assert conv.content_light.max_fall == pytest.approx(ref_fall, rel=1e-5)


def test_temporal_denoise_workspace_stays_under_budget_and_matches_reference():
    """_DenoiseWorkspace must avoid keeping two full-frame 3-channel float32 scratch arrays."""
    ws = _DenoiseWorkspace(1080, 1920)
    unique_buffers: dict[int, int] = {}
    for val in vars(ws).values():
        if isinstance(val, np.ndarray):
            base = val.base if val.base is not None else val
            unique_buffers[id(base)] = base.nbytes
    total_bytes = sum(unique_buffers.values())
    bytes_per_pixel = total_bytes / (1080 * 1920)
    # Previous layout held 47 bytes/pixel (391 MB at 4K). Stripped layout stays <= 30 bytes/pixel.
    assert bytes_per_pixel <= 30.0, (
        f"Workspace too large: {bytes_per_pixel:.1f} bytes/pixel ({total_bytes / 1e6:.1f} MB)"
    )

    # Verify denoising output remains valid on a small noisy clip.
    rng = np.random.default_rng(7)
    base_img = np.full((64, 96, 3), 128, dtype=np.uint8)
    frames = [
        np.clip(base_img.astype(np.int16) + rng.integers(-15, 16, base_img.shape), 0, 255).astype(
            np.uint8
        )
        for _ in range(7)
    ]
    out = [rgb for _, rgb in temporal_denoise_frames(enumerate(frames), strength=75)]
    assert len(out) == 7
    assert np.std(out[3].astype(np.float32)) < np.std(frames[3].astype(np.float32))


def test_video_io_caps_auto_codec_threads_for_4k():
    """Default thread_count=0 must be capped for 4K so FFmpeg does not allocate 10-16+
    full 4K frame-thread buffers."""
    from localsr.core.video_io import _effective_codec_threads

    assert 1 <= _effective_codec_threads(0, 3840, 2160) <= 4
    assert 1 <= _effective_codec_threads(0, 1920, 1080) <= 6
    assert _effective_codec_threads(2, 3840, 2160) == 2


def test_decode_timed_frames_does_not_leak_pyav_side_data_cycles(tmp_path):
    """Reading frame.side_data on every frame creates a VideoFrame <-> SideDataContainer
    reference cycle in PyAV that leaks every decoded 4K AVFrame until full cyclic GC runs."""
    import gc

    import av

    from localsr.core.video_io import decode_timed_frames

    clip = tmp_path / "tiny.mkv"
    with av.open(str(clip), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=30)
        stream.width, stream.height, stream.pix_fmt = 64, 64, "yuv420p"
        rgb = np.full((64, 64, 3), 128, dtype=np.uint8)
        for idx in range(24):
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts = idx
            frame.time_base = Fraction(1, 30)
            for pkt in stream.encode(frame):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)
    del frame, rgb

    gc.collect()
    before_ids = {id(obj) for obj in gc.get_objects() if isinstance(obj, av.VideoFrame)}
    gc.disable()
    try:
        count = 0
        for _ in decode_timed_frames(str(clip)):
            count += 1
        assert count == 24
        leaked = [
            obj
            for obj in gc.get_objects()
            if isinstance(obj, av.VideoFrame) and id(obj) not in before_ids
        ]
        # Only frame 0 (whose side_data was read once for DISPLAYMATRIX) may sit in a cycle;
        # the remaining 23 frames must free immediately via refcounting (O(1), not O(N)).
        assert len(leaked) <= 2, f"Leaked {len(leaked)} av.VideoFrame objects without GC"
    finally:
        gc.enable()
        gc.collect()


def test_sdr_to_hdr_chunk_pixels_splits_4k_without_overchunking():
    """SDR_TO_HDR_CHUNK_PIXELS must be large enough to avoid 0.5M-2M over-chunking
    overhead at 4K while still splitting 4K frames into at least two chunks."""
    assert SDR_TO_HDR_CHUNK_PIXELS >= 4_194_304, (
        f"SDR_TO_HDR_CHUNK_PIXELS={SDR_TO_HDR_CHUNK_PIXELS} over-chunks 4K frames"
    )
    chunk_rows_4k = max(1, SDR_TO_HDR_CHUNK_PIXELS // 3840)
    assert chunk_rows_4k < 2160, (
        f"SDR_TO_HDR_CHUNK_PIXELS={SDR_TO_HDR_CHUNK_PIXELS} does not split 4K frames"
    )


@pytest.mark.parametrize("transfer", ["pq", "hlg"])
def test_sdr_to_hdr_avoids_int64_index_tensor_and_excess_allocations(transfer):
    """SdrToHdr must avoid int64 pixel index promotion (which doubles index memory and
    triggers MPS's 1 GiB heap) and compute display light and transfer curves in place."""
    import torch
    from torch.utils._python_dispatch import TorchDispatchMode

    h, w = 64, 96
    pixel_count = h * w
    rng = np.random.default_rng(11)
    frame_u8 = rng.integers(0, 256, (h, w, 3), dtype=np.uint8)
    conv = SdrToHdr(transfer, strength=0.5, device="cpu")

    int64_pixel_tensors = 0
    full_3ch_f32_allocs = 0

    class _AllocTracker(TorchDispatchMode):
        def __torch_dispatch__(self, func, types, args=(), kwargs=None):
            nonlocal int64_pixel_tensors, full_3ch_f32_allocs
            input_ptrs: set[int] = set()

            def _collect_ptrs(obj) -> None:
                if isinstance(obj, torch.Tensor):
                    input_ptrs.add(obj.data_ptr())
                elif isinstance(obj, (tuple, list)):
                    for item in obj:
                        _collect_ptrs(item)

            _collect_ptrs(args)
            if kwargs:
                _collect_ptrs(list(kwargs.values()))
            out = func(*args, **(kwargs or {}))
            base = func.name().split(".")[0]
            if (
                isinstance(out, torch.Tensor)
                and not base.endswith("_")
                and out.data_ptr() not in input_ptrs
            ):
                if out.dtype == torch.int64 and out.numel() >= pixel_count:
                    int64_pixel_tensors += 1
                if out.dtype == torch.float32 and out.numel() >= pixel_count * 3:
                    full_3ch_f32_allocs += 1
            return out

    with _AllocTracker():
        out = conv(frame_u8)

    assert out.shape == frame_u8.shape and out.dtype == np.float32
    assert int64_pixel_tensors == 0, (
        f"SdrToHdr({transfer}) allocated {int64_pixel_tensors} pixel-sized int64 tensor(s)"
    )
    assert full_3ch_f32_allocs <= 6, (
        f"SdrToHdr({transfer}) allocated {full_3ch_f32_allocs} full 3-channel float32 tensors "
        "(expected <= 6 with in-place display_light and transfer)"
    )


@pytest.mark.parametrize("transfer", ["pq", "hlg"])
def test_sdr_to_hdr_preserves_caller_float32_input_and_matches_reference(transfer):
    """In-place optimization in SdrToHdr must not mutate a caller's CPU float32 array
    and must keep exact 10-bit parity with the reference transfer equations."""
    rng = np.random.default_rng(19)
    frame_f32 = rng.random((64, 96, 3), dtype=np.float32)
    snapshot = frame_f32.copy()

    conv = SdrToHdr(transfer, strength=0.5, device="cpu")
    out = conv(frame_f32)
    np.testing.assert_array_equal(frame_f32, snapshot)

    ref_light = conv.display_light(snapshot)
    ref_sig = (
        (pq_inverse_eotf(ref_light) if transfer == "pq" else hlg_inverse_eotf(ref_light))
        .clamp(0.0, 1.0)
        .numpy()
    )
    np.testing.assert_allclose(out, ref_sig, atol=1e-6, rtol=0)
    ref_10 = np.rint(ref_sig * 1023.0).astype(np.int32)
    out_10 = np.rint(out * 1023.0).astype(np.int32)
    assert int(np.max(np.abs(out_10 - ref_10))) == 0
