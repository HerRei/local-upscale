"""Faces in video: tracking, steadied alignment, fades, and the per-frame restorer.

A stand-in landmarker measures a face that moves along a known path with measurement noise, so the
numbers can be compared with the truth; no detector files are needed.
"""

from __future__ import annotations

import math
import threading

import numpy as np
import pytest
import torch

from localsr.core.faces import landmarks as lm
from localsr.core.faces.landmarks import DetectedFace, FaceLandmarker
from localsr.core.faces.restore import FaceSettings
from localsr.core.faces.track import FaceTracker, five_from, transform_of
from localsr.core.faces.video import VideoFaceRestorer


def _mesh_for(five: np.ndarray) -> np.ndarray:
    """A 478-point mesh whose five alignment points are ``five`` (the eye contour and iris points
    all sit on the eye centre, so their mean is the centre)."""
    mesh = np.zeros((478, 3), np.float32)
    mesh[:, :2] = five.mean(axis=0)
    mesh[list(lm._EYE_A) + [lm._IRIS_A]] = [*five[0], 0]
    mesh[list(lm._EYE_B) + [lm._IRIS_B]] = [*five[1], 0]
    mesh[lm._NOSE_TIP] = [*five[2], 0]
    mesh[lm._MOUTH_A] = [*five[3], 0]
    mesh[lm._MOUTH_B] = [*five[4], 0]
    return mesh


class _Truth:
    """A face that drifts across the frames, measured with noise."""

    def __init__(self, noise: float, seed: int = 0, frames: int = 80) -> None:
        self.rng = np.random.default_rng(seed)
        self.noise = noise
        self.frame = -1
        self.frames = frames
        self.visible = True

    def true_five(self, frame: int) -> np.ndarray:
        t = frame / self.frames
        return five_from(
            np.array([300 + 120 * t, 250 + 20 * math.sin(4 * t), math.log(0.6 + 0.2 * t), 0.15 * t])
        )

    def measured(self, frame: int) -> np.ndarray:
        five = self.true_five(frame)
        iod = float(np.linalg.norm(five[1] - five[0]))
        return (five + self.rng.normal(0, self.noise * iod, five.shape)).astype(np.float32)


class _Landmarker(FaceLandmarker):
    def __init__(self, truth: _Truth) -> None:  # noqa: D107 - no bundle
        self.truth = truth
        self.detections = 0

    def detect(self, rgb, *, min_face=32.0, threshold=0.5, refine=True):
        self.detections += 1
        if not self.truth.visible:
            return []
        five = self.truth.measured(self.truth.frame)
        return [DetectedFace(box=(0, 0, 1, 1), score=0.9, five=five, mesh=_mesh_for(five))]

    def mesh_at(self, rgb, crop_to_photo):
        if not self.truth.visible:
            return None
        five = self.truth.measured(self.truth.frame)
        return _mesh_for(five), 5.0


def _frames(truth: _Truth, tracker: FaceTracker, count: int):
    blank = np.zeros((10, 10, 3), np.float32)
    for index in range(count):
        truth.frame = index
        yield tracker.update(blank)


def _errors(sequence: np.ndarray, truth: np.ndarray) -> tuple[float, float]:
    """Frame-to-frame jitter (rms of the first difference of the error) and tracking error (rms),
    both in eye distances."""
    residual = sequence - truth
    iod = np.linalg.norm(truth[:, 1] - truth[:, 0], axis=1)
    jitter = np.sqrt(
        ((np.linalg.norm(np.diff(residual, axis=0), axis=2) / iod[1:, None]) ** 2).mean()
    )
    error = np.sqrt(((np.linalg.norm(residual, axis=2) / iod[:, None]) ** 2).mean())
    return float(jitter), float(error)


def test_the_tracker_holds_a_face_steadier_than_its_raw_measurements():
    truth = _Truth(noise=0.02)
    tracker = FaceTracker(_Landmarker(truth), min_face=40, detect_every=6)
    smoothed, measured, exact = [], [], []
    for index, tracks in enumerate(_frames(truth, tracker, 70)):
        assert len(tracks) == 1
        smoothed.append(tracks[0].smoothed)
        measured.append(tracks[0].face.five)
        exact.append(truth.true_five(index))
    smoothed, measured, exact = map(np.array, (smoothed, measured, exact))
    # Measured points carry a fixed per-person offset from the template's shape; the filter works
    # on the fitted transform, so compare the fitted transform of both with the truth.
    fitted_raw = np.array([five_from(transform_of(m)) for m in measured])
    raw_jitter, raw_error = _errors(fitted_raw, exact)
    jitter, error = _errors(smoothed, exact)
    assert jitter < 0.6 * raw_jitter
    # The price of the steadiness is a little lag on a fast move (here half an eye distance a second).
    assert error < 0.05


def test_the_tracker_follows_a_moving_face_without_lagging_more_than_a_little():
    truth = _Truth(noise=0.0)
    tracker = FaceTracker(_Landmarker(truth), min_face=40, detect_every=6)
    last = None
    for index, tracks in enumerate(_frames(truth, tracker, 70)):
        last = (tracks[0].smoothed, truth.true_five(index))
    iod = float(np.linalg.norm(last[1][1] - last[1][0]))
    assert float(np.linalg.norm(last[0] - last[1], axis=1).mean()) < 0.03 * iod


def test_the_detector_runs_only_at_the_cadence_and_not_for_a_face_that_is_tracked():
    truth = _Truth(noise=0.01)
    landmarker = _Landmarker(truth)
    tracker = FaceTracker(landmarker, min_face=40, detect_every=10)
    list(_frames(truth, tracker, 60))
    assert landmarker.detections == 6
    assert len(tracker.tracks) == 1


def test_a_new_face_fades_in_and_a_lost_face_fades_out_then_goes():
    truth = _Truth(noise=0.0)
    tracker = FaceTracker(_Landmarker(truth), min_face=40, detect_every=3, fade_frames=6)
    weights = []
    for index in range(40):
        truth.frame = index
        truth.visible = 5 <= index < 20
        tracks = tracker.update(np.zeros((10, 10, 3), np.float32))
        weights.append(tracks[0].weight if tracks else 0.0)
    assert weights[:6] == [0.0] * 5 + [pytest.approx(1 / 6)] or weights[5] == pytest.approx(1 / 6)
    rise = [w for w in weights[5:12]]
    assert all(b >= a for a, b in zip(rise, rise[1:], strict=False)) and rise[-1] == 1.0
    assert weights[19] == 1.0
    # Never a jump: each step changes the weight by at most one fade step.
    assert max(abs(b - a) for a, b in zip(weights, weights[1:], strict=False)) <= 1 / 6 + 1e-9
    assert weights[-1] == 0.0 and tracker.tracks == []


def test_the_video_restorer_leaves_frames_without_faces_untouched_and_adds_the_change_on_faces():
    truth = _Truth(noise=0.0, frames=30)
    landmarker = _Landmarker(truth)
    settings = FaceSettings(min_eye_distance=20.0)
    restorer = VideoFaceRestorer(
        landmarker, lambda crops: crops + 0.0, settings, detect_every=2, fade_frames=2
    )
    rng = np.random.default_rng(2)
    frame = rng.random((500, 700, 3)).astype(np.float32)
    # The identity model returns every frame exactly.
    for index in range(10):
        truth.frame = index
        assert np.array_equal(restorer.process(frame), frame)
    assert restorer.faces_restored >= 8
    assert restorer.faces_seen >= restorer.faces_restored
    # A face below the size the model needs is seen, not restored.
    tiny = VideoFaceRestorer(
        landmarker,
        lambda crops: crops + 0.0,
        FaceSettings(min_eye_distance=10_000.0),
        detect_every=2,
        fade_frames=2,
    )
    for index in range(4):
        truth.frame = index
        tiny.process(frame)
    assert tiny.faces_seen > 0 and tiny.faces_restored == 0

    def sharpen(crops):
        return np.clip(
            crops + 0.05 * np.sign(np.sin(np.arange(512) * 2.1))[None, None, :, None], 0, 1
        )

    restorer = VideoFaceRestorer(landmarker, sharpen, settings, detect_every=2, fade_frames=2)
    changes = []
    for index in range(10):
        truth.frame = index
        out = restorer.process(frame)
        changes.append(float(np.abs(out - frame).sum()))
    # The strength ramps in over the fade and then holds steady: no pop from frame to frame.
    assert changes[0] == 0.0 or changes[0] < changes[-1]
    assert changes[-1] > 0
    steady = changes[4:]
    # (the face grows a few percent a frame in this clip, so the change grows with it)
    assert max(abs(b - a) / a for a, b in zip(steady, steady[1:], strict=False)) < 0.06
    truth.visible = False
    for _ in range(12):
        out = restorer.process(frame)
    assert np.array_equal(out, frame)


def test_the_restorers_memory_of_the_change_smooths_a_model_that_flickers():
    truth = _Truth(noise=0.0, frames=30)
    landmarker = _Landmarker(truth)
    flip = [0]

    def flicker(crops):
        flip[0] += 1
        sign = 1.0 if flip[0] % 2 else -1.0
        pattern = np.sign(np.sin(np.arange(512) * 2.1))[None, None, :, None]
        return np.clip(crops + sign * 0.06 * pattern, 0, 1)

    frame = np.full((500, 700, 3), 0.5, np.float32)
    swings = {}
    for memory in (0.0, 0.5):
        flip[0] = 0
        restorer = VideoFaceRestorer(
            landmarker, flicker, FaceSettings(), detect_every=2, fade_frames=1, change_memory=memory
        )
        outs = []
        for index in range(14):
            truth.frame = index
            outs.append(restorer.process(frame))
        swings[memory] = float(
            np.mean([np.abs(b - a).mean() for a, b in zip(outs[6:], outs[7:], strict=False)])
        )
    assert swings[0.5] < 0.5 * swings[0.0]


# ---- a whole video job -------------------------------------------------------------------------


def _video_job(tmp_path, monkeypatch, *, texture: float, strength: float = 1.0, hdr=False):
    """Run a short lossless clip through the real engine with a tiny 2x upscaler and, after it,
    the Faces step with a tiny NAFNet and a stand-in landmarker that follows a moving face."""
    from fractions import Fraction

    import av
    import spandrel.architectures.ESRGAN as esrgan
    import spandrel.architectures.NAFNet.__arch.NAFNet_arch as nafnet
    from safetensors.torch import save_file

    from localsr.core.inference import InferenceEngine
    from localsr.core.model_adapter import ModelAdapter
    from localsr.core.video_io import decode_timed_frames
    from localsr.core.video_pipeline import VideoFacesConfig, VideoJobConfig, run_video_job

    width, height, frames, fps = 320, 240, 8, 12
    source = tmp_path / "in.mp4"
    rng = np.random.default_rng(4)
    base = rng.integers(40, 200, (height, width, 3), dtype=np.uint8)
    with av.open(str(source), mode="w", format="mp4") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.options = {"lossless": "1", "lag-in-frames": "0"}
        for index in range(frames):
            frame = av.VideoFrame.from_ndarray(np.roll(base, index, axis=1), format="rgb24")
            frame.pts, frame.time_base = index, Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)

    torch.manual_seed(2)
    up = esrgan.ESRGAN(in_nc=3, out_nc=3, num_filters=8, num_blocks=1, scale=2).state_dict()
    torch.save(up, tmp_path / "up.pth")
    net = nafnet.NAFNet(
        img_channel=3,
        width=8,
        middle_blk_num=1,
        enc_blk_nums=[1, 1, 1, 2],
        dec_blk_nums=[1, 1, 1, 1],
    )
    with torch.no_grad():
        net.ending.bias.zero_()
        net.ending.weight.mul_(texture) if texture else net.ending.weight.zero_()
    save_file(
        {k: v.contiguous() for k, v in net.state_dict().items()}, str(tmp_path / "face.safetensors")
    )

    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    engine = InferenceEngine(adapter)
    truth = _Truth(noise=0.0, frames=frames)
    # A face of 60 px between the eyes at the centre of the 2x output, which is the picture the
    # Faces step sees (it runs after the main model).
    still = five_from(np.array([320.0, 240.0, math.log(60 / 126.0), 0.0]))
    truth.true_five = lambda frame: still
    truth.measured = lambda frame: still.copy()
    config = VideoJobConfig(
        video_path=str(source),
        model_path=str(tmp_path / "up.pth"),
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=adapter.inspect(str(tmp_path / "up.pth")),
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=2,
        faces=VideoFacesConfig(
            model_path=str(tmp_path / "face.safetensors"),
            model_info=adapter.inspect(str(tmp_path / "face.safetensors")),
            strength=strength,
            detect_every=2,
            landmarker=_Landmarker(truth),
        ),
    )
    result = run_video_job(config, engine, threading.Event())
    out = [np.asarray(f.rgb) for f in decode_timed_frames(str(tmp_path / "out.mkv"))]
    return out, result


def test_a_video_whose_faces_model_returns_its_input_comes_out_as_without_the_step(
    tmp_path, monkeypatch
):
    with_step, _ = _video_job(tmp_path, monkeypatch, texture=0.0)
    other = tmp_path / "plain"
    other.mkdir()
    # The same clip and upscaler with a zero-strength Faces step is the reference.
    without, _ = _video_job(other, monkeypatch, texture=0.0, strength=0.0)
    assert len(with_step) == len(without) == 8
    for a, b in zip(with_step, without, strict=True):
        assert np.array_equal(a, b)


def test_a_video_with_a_face_model_changes_the_face_region_of_every_frame_and_nothing_else(
    tmp_path, monkeypatch
):
    changed, _ = _video_job(tmp_path, monkeypatch, texture=40.0)
    other = tmp_path / "plain"
    other.mkdir()
    reference, _ = _video_job(other, monkeypatch, texture=40.0, strength=0.0)
    for index, (a, b) in enumerate(zip(changed, reference, strict=True)):
        diff = np.abs(a.astype(np.int16) - b.astype(np.int16)).max(axis=2) > 0
        if index >= 2:  # the change fades in over the first frames
            assert diff[150:330, 220:420].sum() > 500
        assert not diff[:30].any() and not diff[:, :60].any() and not diff[:, 580:].any()


def test_faces_on_a_video_that_keeps_its_hdr_is_refused_like_the_other_finish_steps():
    from types import SimpleNamespace

    from localsr.core.video_chain import _require_sdr_for_finish
    from localsr.core.video_io import VideoStageError

    frames = [SimpleNamespace(frame=SimpleNamespace(rgb=np.zeros((4, 4, 3), np.uint8)))]
    kept = SimpleNamespace(preserve_hdr=True, high_depth_sdr=False)
    with pytest.raises(VideoStageError, match="Faces, Dehalo, Natural sharpen and Film grain"):
        list(_require_sdr_for_finish(kept)(iter(frames)))
    sdr = SimpleNamespace(preserve_hdr=False, high_depth_sdr=False)
    assert len(list(_require_sdr_for_finish(sdr)(iter(frames)))) == 1


def test_the_video_chain_adds_the_check_when_only_faces_is_set(monkeypatch):
    from types import SimpleNamespace

    from localsr.core import video_chain

    class Reached(Exception):
        pass

    def check(_ctx):
        raise Reached

    monkeypatch.setattr(video_chain, "_require_sdr_for_finish", check)
    config = SimpleNamespace(postprocess_stages=(), faces=object())
    with pytest.raises(Reached):
        video_chain.build_video_stages(SimpleNamespace(config=config))
    # Neither a finish step nor Faces: no check, and the chain goes on (to the missing fields).
    config = SimpleNamespace(postprocess_stages=(), faces=None)
    with pytest.raises(AttributeError):
        video_chain.build_video_stages(SimpleNamespace(config=config))


def test_faces_stage_keeps_float32_high_depth_frames_in_unit_range(monkeypatch):
    import threading
    from fractions import Fraction
    from types import SimpleNamespace

    from localsr.core.faces import video as faces_video
    from localsr.core.video_chain import StreamFrame, _faces_stage
    from localsr.core.video_io import TimedVideoFrame
    from localsr.core.video_pipeline import VideoFacesConfig

    seen: dict[str, object] = {}

    class _SpyRestorer:
        def __init__(self, landmarker, restorer, settings, *, fps, detect_every):
            pass

        def process(self, source: np.ndarray) -> np.ndarray:
            seen["dtype"] = source.dtype
            seen["min"] = float(source.min())
            seen["max"] = float(source.max())
            out = source.copy()
            out[4:12, 4:12, :] = 0.75
            return out

    class _StubEngine:
        def loaded_model(self, _path):
            return (None, "cpu", "fp32")

        def switch_model(self, _path):
            pass

    monkeypatch.setattr(faces_video, "VideoFaceRestorer", _SpyRestorer)
    faces = VideoFacesConfig(model_path="face.pth", model_info=object(), landmarker=object())
    ctx = SimpleNamespace(
        config=SimpleNamespace(faces=faces),
        engine=_StubEngine(),
        cancel_event=threading.Event(),
        fps=30.0,
        check_cancelled=lambda: None,
    )
    frame_in = TimedVideoFrame(
        0,
        np.full((16, 16, 3), 0.5, dtype=np.float32),
        Fraction(0),
        Fraction(1, 30),
        Fraction(1, 30),
    )
    frame_out = next(_faces_stage(ctx)(iter([StreamFrame(frame=frame_in)]))).frame
    assert seen["dtype"] == np.float32
    assert seen["min"] == pytest.approx(0.5, abs=1e-5)
    assert seen["max"] == pytest.approx(0.5, abs=1e-5)
    assert frame_out.rgb.dtype == np.float32
    assert np.allclose(frame_out.rgb[8, 8], [0.75, 0.75, 0.75], atol=1e-5)
    assert np.allclose(frame_out.rgb[0, 0], [0.5, 0.5, 0.5], atol=1e-5)


def test_hdr_preserve_with_faces_warns_and_skips_instead_of_failing(tmp_path):
    import threading
    from fractions import Fraction
    from types import SimpleNamespace

    import av

    from localsr.core.video_pipeline import VideoFacesConfig, VideoJobConfig, run_video_job

    src = tmp_path / "hdr10.mkv"
    with av.open(str(src), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=Fraction(24, 1))
        stream.width = 16
        stream.height = 16
        stream.pix_fmt = "yuv420p10le"
        stream.codec_context.color_primaries = 9
        stream.codec_context.color_trc = 16
        stream.codec_context.colorspace = 9
        stream.codec_context.color_range = 1
        for i in range(2):
            f = av.VideoFrame.from_ndarray(
                np.full((16, 16, 3), 0.25 + 0.1 * i, dtype=np.float32), format="gbrpf32le"
            ).reformat(
                format="yuv420p10le",
                src_colorspace=9,
                dst_colorspace=9,
                src_color_range=2,
                dst_color_range=1,
            )
            f.color_primaries = 9
            f.color_trc = 16
            f.colorspace = 9
            f.color_range = 1
            for pkt in stream.encode(f):
                container.mux(pkt)
        for pkt in stream.encode():
            container.mux(pkt)

    loaded_paths: list[str] = []

    class _StubEngine:
        def load_model(self, path, device, prec, info, **kw):
            loaded_paths.append(path)

        def switch_model(self, path):
            assert path in loaded_paths

        def process_frame(
            self,
            img_tensor,
            model_info,
            tile_size,
            halo,
            cancel_event,
            progress_callback,
            safe_memory,
            tile_callback=None,
            whole_frame=True,
            float_output=False,
            expected_video_frames=None,
        ):
            arr = img_tensor.detach().cpu().numpy()
            return arr.astype(np.float32) if float_output else np.rint(arr * 255.0).astype(np.uint8)

        def release_model(self):
            pass

    hat_1x = SimpleNamespace(architecture="HAT", scale=1, in_channels=3, out_channels=3)
    face_1x = SimpleNamespace(architecture="CodeFormer", scale=1, in_channels=3, out_channels=3)
    dst = tmp_path / "out.mkv"
    warnings: list[str] = []
    cfg = VideoJobConfig(
        video_path=str(src),
        model_path="hat1x.pth",
        output_video_path=str(dst),
        model_info=hat_1x,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=4,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        hdr_mode="preserve",
        faces=VideoFacesConfig(model_path="face.pth", model_info=face_1x),
    )
    result = run_video_job(cfg, _StubEngine(), threading.Event(), warning_callback=warnings.append)
    assert dst.exists()
    assert result.output_path == str(dst)
    assert result.frames_processed == 2
    assert any("Faces was skipped" in w for w in warnings)
    assert "face.pth" not in loaded_paths


def test_video_face_restorer_scales_min_face_for_4k_and_8k_frames():
    """VideoFaceRestorer downscales frames to track_long_side (1280) before tracking; it must
    scale min_face by the same factor (matching photo find_faces) so 80-115 px faces in 4K/8K
    frames are not filtered out before eye-distance checking."""
    seen_min_faces: list[tuple[tuple[int, int], float]] = []

    class _SizeFilteringLandmarker(FaceLandmarker):
        def __init__(self) -> None:  # noqa: D107
            pass

        def detect(self, rgb, *, min_face=32.0, threshold=0.5, refine=True):
            seen_min_faces.append((rgb.shape[:2], float(min_face)))
            # A face that is 90 px wide in 4K (30 px in 1280 px downscaled coordinates).
            face_w_small = 30.0
            if face_w_small < min_face:
                return []
            # Eye distance is ~half the face width (~15 px in small -> 45 px in 4K >= 20 px).
            cx, cy, half_iod = 640.0, 360.0, 7.5
            five = np.array(
                [
                    [cx - half_iod, cy - 3.0],
                    [cx + half_iod, cy - 3.0],
                    [cx, cy + 2.0],
                    [cx - 5.0, cy + 8.0],
                    [cx + 5.0, cy + 8.0],
                ],
                dtype=np.float32,
            )
            return [
                DetectedFace(
                    box=(cx - 15.0, cy - 15.0, face_w_small, face_w_small),
                    score=0.95,
                    five=five,
                    mesh=_mesh_for(five),
                )
            ]

        def mesh_at(self, rgb, crop_to_photo):
            return None

    frame_4k = np.full((2160, 3840, 3), 0.5, dtype=np.float32)
    restorer = VideoFaceRestorer(
        _SizeFilteringLandmarker(),
        restore=lambda crops: crops,
        settings=FaceSettings(min_eye_distance=20.0),
    )
    restorer.process(frame_4k)
    assert len(seen_min_faces) == 1
    small_shape, passed_min_face = seen_min_faces[0]
    assert small_shape == (720, 1280)
    assert passed_min_face == pytest.approx(20.0 * 2.0 * (1280.0 / 3840.0), rel=1e-4)
    assert restorer.faces_restored == 1


@pytest.mark.parametrize(
    ("seen", "restored", "note"),
    [
        (0, 0, "No faces were found."),
        (5, 0, "The faces were too small to restore."),
        (5, 5, None),
    ],
)
def test_faces_on_a_video_says_when_no_face_was_restored(monkeypatch, seen, restored, note):
    """Photos say "No faces were found."; a video run with Faces says it too."""
    import threading
    from fractions import Fraction
    from types import SimpleNamespace

    from localsr.core.faces import video as faces_video
    from localsr.core.video_chain import StreamFrame, _faces_stage
    from localsr.core.video_io import TimedVideoFrame
    from localsr.core.video_pipeline import VideoFacesConfig

    class _CountingRestorer:
        def __init__(self, landmarker, restorer, settings, *, fps, detect_every):
            self.faces_seen = seen
            self.faces_restored = restored

        def process(self, source: np.ndarray) -> np.ndarray:
            return source

    notes: list[str] = []

    class _StubEngine:
        def loaded_model(self, _path):
            return (None, "cpu", "fp32")

        def switch_model(self, _path):
            pass

        def add_note(self, text):
            notes.append(text)

    monkeypatch.setattr(faces_video, "VideoFaceRestorer", _CountingRestorer)
    faces = VideoFacesConfig(model_path="face.pth", model_info=object(), landmarker=object())
    ctx = SimpleNamespace(
        config=SimpleNamespace(faces=faces),
        engine=_StubEngine(),
        cancel_event=threading.Event(),
        fps=30.0,
        check_cancelled=lambda: None,
    )
    frames = [
        StreamFrame(
            frame=TimedVideoFrame(
                index,
                np.full((8, 8, 3), 0.5, dtype=np.float32),
                Fraction(index, 30),
                Fraction(1, 30),
                Fraction(1, 30),
            )
        )
        for index in range(3)
    ]
    assert len(list(_faces_stage(ctx)(iter(frames)))) == 3
    assert notes == ([note] if note else [])


def test_video_face_restorer_routes_below_48px_tracks_from_source_frame():
    from localsr.core.faces.align import TEMPLATE_EYE_DISTANCE
    from localsr.core.faces.paste import PasteOptions

    # Source frame is 320x240, upscaled 2x to 640x480; face has 30 px eye distance in source (<48 px).
    five_src = five_from(np.array([160.0, 120.0, math.log(30.0 / TEMPLATE_EYE_DISTANCE), 0.0]))
    five_up = (five_src + 0.5) * 2.0 - 0.5

    class _FixedLandmarker(FaceLandmarker):
        def __init__(self) -> None:
            pass

        def detect(self, rgb, *, min_face=32.0, threshold=0.5, refine=True):
            return [
                DetectedFace(
                    box=(260.0, 180.0, 120.0, 120.0),
                    score=0.95,
                    five=five_up,
                    mesh=_mesh_for(five_up),
                )
            ]

        def mesh_at(self, rgb, crop_to_photo):
            return _mesh_for(five_up), 6.0

    source_frame = np.full((240, 320, 3), 0.4, dtype=np.float32)
    upscaled_frame = np.full((480, 640, 3), 0.4, dtype=np.float32)
    texture = (0.08 * np.sign(np.sin(np.arange(512) * 1.3))[None, :, None]).astype(np.float32)
    large_calls = 0
    small_calls = 0

    def large_runner(crops: np.ndarray) -> np.ndarray:
        nonlocal large_calls
        large_calls += 1
        return crops

    def small_runner(crops: np.ndarray) -> np.ndarray:
        nonlocal small_calls
        small_calls += 1
        return crops + texture

    restorer = VideoFaceRestorer(
        _FixedLandmarker(),
        large_runner,
        FaceSettings(min_source_eye_distance=16.0, paste=PasteOptions(tone=0.0)),
        small_restore=small_runner,
        fade_frames=1,
    )
    out = restorer.process(upscaled_frame, source_frame=source_frame)
    assert (large_calls, small_calls) == (0, 1)
    assert (restorer.faces_restored, restorer.small_faces_restored) == (1, 1)
    assert float(np.abs(out - upscaled_frame).max()) > 0.02
