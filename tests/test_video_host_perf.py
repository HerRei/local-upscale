"""Regression and parity tests for host-side video per-frame copy/scan wins."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import numpy as np
import torch

from localsr.core import video_chain
from localsr.core.faces.restore import FaceSettings
from localsr.core.faces.video import VideoFaceRestorer
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.video_pipeline import VideoFacesConfig, VideoFixStage, VideoJobConfig


class _EmptyLandmarker:
    def detect(self, frame: np.ndarray, *, min_face: float | None = None):
        return []


def _dummy_model_info(architecture: str = "NAFNet", scale: int = 1) -> NormalizedModelInfo:
    return NormalizedModelInfo(
        architecture=architecture,
        scale=scale,
        in_channels=3,
        out_channels=3,
        tiling_supported=True,
        half_supported=True,
        size_requirements_min=16,
        size_requirements_mult=1,
        filename="dummy.pth",
        warnings=[],
    )


class _DummyFrame:
    def __init__(self, rgb: np.ndarray, index: int = 0) -> None:
        self.rgb = rgb
        self.pts = index
        self.time_base = None

    def with_pixels(self, rgb: np.ndarray) -> _DummyFrame:
        return _DummyFrame(rgb, self.pts)


def _dummy_stream_frame(rgb: np.ndarray, *, index: int = 0) -> video_chain.StreamFrame:
    return video_chain.StreamFrame(frame=_DummyFrame(rgb, index), frame_index=index)


def _dummy_context(
    *, float_frames: bool = False, faces: VideoFacesConfig | None = None
) -> video_chain.VideoChainContext:
    engine = SimpleNamespace(
        switch_model=lambda path: None,
        loaded_model=lambda path: (object(), torch.device("cpu"), torch.float32),
        process_frame=None,
        add_note=lambda _msg: None,
    )
    config = VideoJobConfig(
        video_path="in.mp4",
        output_video_path="out.mp4",
        model_path="m.pth",
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=8,
        safe_memory=False,
        faces=faces,
    )
    return video_chain.VideoChainContext(
        config=config,
        engine=engine,
        cancel_event=threading.Event(),
        preserve_hdr=float_frames,
        transfer=1,
        precision_str="fp32",
        fps=25.0,
        interpolation=None,
        before_upscale=False,
        total_frames=1,
        remaining_time=None,
        model_info=None,
        native_scale=1,
        output_scale=1,
        skip_primary_sr=False,
        use_face_aware=False,
        output_width=20,
        output_height=16,
        job_started_at=0.0,
        colour_index=None,
        has_preprocess_stages=False,
        stage_offsets=[0.0],
        stage_spans=[1.0],
        primary_stage_index=None,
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
        keep_partial=None,
        now_fn=lambda: 0.0,
        detect_faces_fn=lambda *a, **kw: [],
        process_face_aware_fn=lambda *a, **kw: None,
        deflicker_fn=lambda *a, **kw: None,
        prefetch_fn=lambda *a, **kw: None,
        release_after_last_fn=lambda *a, **kw: None,
        should_keep_partial_fn=lambda: False,
        colour_keyframe_interval=10,
    )


def test_video_face_restorer_returns_input_identity_when_no_faces():
    restorer = VideoFaceRestorer(_EmptyLandmarker(), lambda crops: crops, FaceSettings())
    frame = np.linspace(0.0, 1.0, 64 * 80 * 3, dtype=np.float32).reshape(64, 80, 3)

    out = restorer.process(frame)

    assert out is frame
    assert restorer.frames == 1
    assert restorer.faces_seen == 0
    assert restorer.faces_restored == 0


def test_faces_stage_short_circuits_identity_return_without_diff_scan(monkeypatch):
    faces_cfg = VideoFacesConfig(
        model_path="face.pth",
        model_info=_dummy_model_info("CodeFormer", scale=1),
        landmarker=_EmptyLandmarker(),
    )
    ctx = _dummy_context(float_frames=False, faces=faces_cfg)
    rgb = np.arange(32 * 40 * 3, dtype=np.uint8).reshape(32, 40, 3)
    item = _dummy_stream_frame(rgb)

    class _IdentityRestorer:
        faces_seen = 0
        faces_restored = 0

        def process(self, frame: np.ndarray) -> np.ndarray:
            return frame

    import localsr.core.faces.model as faces_model
    import localsr.core.faces.video as faces_video

    monkeypatch.setattr(faces_video, "VideoFaceRestorer", lambda *a, **kw: _IdentityRestorer())
    monkeypatch.setattr(faces_model, "torch_restorer", lambda *a, **kw: lambda x: x)

    any_calls: list[tuple[int, ...]] = []
    real_any = np.any

    def _spy_any(arr, *args, **kwargs):
        any_calls.append(np.shape(arr))
        return real_any(arr, *args, **kwargs)

    monkeypatch.setattr(video_chain.np, "any", _spy_any)

    stage = video_chain._faces_stage(ctx)
    results = list(stage(iter([item])))

    assert len(results) == 1
    assert results[0] is item
    assert any_calls == [], (
        f"Expected zero full-frame np.any diff scans on no-face frame, got {any_calls}"
    )


def test_faces_stage_with_restored_pixels_matches_exact_output(monkeypatch):
    faces_cfg = VideoFacesConfig(
        model_path="face.pth",
        model_info=_dummy_model_info("CodeFormer", scale=1),
        landmarker=_EmptyLandmarker(),
    )
    ctx = _dummy_context(float_frames=False, faces=faces_cfg)
    rng = np.random.default_rng(19)
    rgb = rng.integers(0, 256, size=(24, 32, 3), dtype=np.uint8)
    item = _dummy_stream_frame(rgb)

    class _PatchRestorer:
        faces_seen = 1
        faces_restored = 1

        def process(self, frame: np.ndarray) -> np.ndarray:
            out = frame.copy()
            out[4:10, 6:14, :] = np.clip(out[4:10, 6:14, :] + 0.25, 0.0, 1.0)
            return out

    import localsr.core.faces.model as faces_model
    import localsr.core.faces.video as faces_video

    monkeypatch.setattr(faces_video, "VideoFaceRestorer", lambda *a, **kw: _PatchRestorer())
    monkeypatch.setattr(faces_model, "torch_restorer", lambda *a, **kw: lambda x: x)

    stage = video_chain._faces_stage(ctx)
    out_item = list(stage(iter([item])))[0]

    expected = rgb.copy()
    patch = np.clip(rgb[4:10, 6:14].astype(np.float32) / 255.0 + 0.25, 0.0, 1.0)
    expected[4:10, 6:14] = np.rint(patch * 255.0).astype(np.uint8)
    assert np.array_equal(out_item.frame.rgb, expected)
    assert not np.array_equal(rgb[4:10, 6:14], expected[4:10, 6:14])


def test_fix_model_stage_skips_redundant_numpy_copy_and_preserves_ownership(monkeypatch):
    for float_frames in (False, True):
        ctx = _dummy_context(float_frames=float_frames)
        rng = np.random.default_rng(7)
        if float_frames:
            hwc = rng.random((16, 20, 3), dtype=np.float32)
            out_chw = np.ascontiguousarray(hwc.transpose(2, 0, 1))
        else:
            hwc = rng.integers(0, 256, size=(16, 20, 3), dtype=np.uint8)
            out_chw = hwc.transpose(2, 0, 1)
        expected = (
            torch.from_numpy(out_chw.copy()).float()
            if float_frames
            else torch.from_numpy(out_chw.copy()).float().div_(255.0)
        )
        returned_buf = out_chw.copy()
        ctx.engine.process_frame = lambda _buf=returned_buf, **_kw: _buf

        array_copy_calls = 0
        real_np_array = np.array

        def _spy_np_array(*args, _orig=real_np_array, **kwargs):
            nonlocal array_copy_calls
            if kwargs.get("copy") is True:
                array_copy_calls += 1
            return _orig(*args, **kwargs)

        monkeypatch.setattr(video_chain.np, "array", _spy_np_array)

        stage_def = VideoFixStage(
            step_id="denoise",
            model_id="m",
            model_path="m.pth",
            model_info=_dummy_model_info("NAFNet", scale=1),
        )
        step_ctx = video_chain.VideoStepContext(
            shared=ctx, stage_index=0, is_final_stage=False, report_tiles=True
        )
        stage_fn = video_chain._build_fix_model_stage(stage_def, step_ctx)
        item = _dummy_stream_frame(hwc)
        out_item = list(stage_fn(iter([item])))[0]

        assert array_copy_calls == 0, (
            f"Unexpected np.array(..., copy=True) for float_frames={float_frames}"
        )
        assert out_item.tensor is not None
        assert torch.equal(out_item.tensor, expected)
        returned_buf[...] = 0
        assert torch.equal(out_item.tensor, expected)


def test_fix_model_stage_non_reporting_uses_native_sdr_view_without_pil_merge(monkeypatch):
    ctx = _dummy_context(float_frames=False)
    rng = np.random.default_rng(13)
    hwc = rng.integers(0, 256, size=(16, 20, 3), dtype=np.uint8)
    chw_view = hwc.transpose(2, 0, 1)
    ctx.engine.process_frame = lambda **_kw: chw_view

    def _fail_pil_merge(*_args, **_kwargs):
        raise AssertionError("uint8_chw_to_rgb_hwc should not be called for interleaved CHW view")

    monkeypatch.setattr(video_chain, "uint8_chw_to_rgb_hwc", _fail_pil_merge)

    stage_def = VideoFixStage(
        step_id="denoise",
        model_id="m",
        model_path="m.pth",
        model_info=_dummy_model_info("NAFNet", scale=1),
    )
    step_ctx = video_chain.VideoStepContext(
        shared=ctx, stage_index=0, is_final_stage=False, report_tiles=False
    )
    stage_fn = video_chain._build_fix_model_stage(stage_def, step_ctx)
    item = _dummy_stream_frame(hwc)
    out_item = list(stage_fn(iter([item])))[0]
    assert np.array_equal(out_item.frame.rgb, hwc)
