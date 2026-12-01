"""Film grain on video: a new pattern each frame, the same strength every frame, after the main model."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import av
import numpy as np
import pytest
import torch

from localsr.core.grain import add_grain, add_grain_to_frame
from localsr.core.inference import InferenceEngine
from localsr.core.video_io import decode_timed_frames
from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig, run_video_job

FLAT = 128


def flat(height=96, width=128, value=FLAT, dtype=np.uint8):
    return np.full((height, width, 3), value, dtype=dtype)


def grain_of(frame_number, **kwargs):
    params = {"strength": 40, "seed": 5, **kwargs}
    out = add_grain_to_frame(flat(), frame=frame_number, **params)
    return out.astype(np.float32) - FLAT


def test_every_frame_gets_its_own_pattern_and_the_same_one_again_on_a_rerun():
    first, second = grain_of(0), grain_of(1)
    assert not np.array_equal(first, second)
    np.testing.assert_array_equal(first, grain_of(0))
    # A different seed gives a different sequence.
    assert not np.array_equal(first, grain_of(0, seed=6))


def test_the_strength_is_the_same_on_every_frame_and_follows_the_setting():
    spreads = [float(grain_of(n).std()) for n in range(24)]
    # 40 % of the 0.1 range is 0.04 * 255 = 10.2 levels; rounding adds a hair.
    assert np.mean(spreads) == pytest.approx(10.2, rel=0.03)
    assert max(spreads) - min(spreads) < 0.04 * np.mean(spreads)
    twice = float(grain_of(0, strength=80).std())
    assert twice == pytest.approx(2 * spreads[0], rel=0.05)


def test_no_pattern_stays_put_from_frame_to_frame():
    stack = np.stack([grain_of(n)[:, :, 0] for n in range(32)])
    # Neighbouring frames are uncorrelated (a fixed pattern would give 1).
    lag = [np.corrcoef(stack[n].ravel(), stack[n + 1].ravel())[0, 1] for n in range(31)]
    assert max(abs(c) for c in lag) < 0.03
    # Averaged over time the grain cancels like independent noise: 1/sqrt(32) of one frame,
    # whereas a static pattern would keep its full spread.
    assert stack.mean(axis=0).std() < stack.std() * 1.5 / np.sqrt(32)


@pytest.mark.parametrize("size", [1.0, 2.0, 4.0])
def test_a_larger_size_is_coarser_with_the_same_strength(size):
    stack = np.stack([grain_of(n, size=size)[:, :, 0] for n in range(6)])
    assert stack.std() == pytest.approx(10.2, rel=0.06)
    side = np.mean([np.corrcoef(g[:, :-1].ravel(), g[:, 1:].ravel())[0, 1] for g in stack])
    expected_floor = {1.0: -0.05, 2.0: 0.15, 4.0: 0.7}[size]
    assert side > expected_floor
    if size == 1.0:
        assert side < 0.05


def test_mono_grain_moves_every_channel_alike_and_colour_grain_does_not():
    mono = grain_of(3)
    np.testing.assert_array_equal(mono[:, :, 0], mono[:, :, 1])
    np.testing.assert_array_equal(mono[:, :, 1], mono[:, :, 2])
    colour = grain_of(3, colour=True)
    assert not np.array_equal(colour[:, :, 0], colour[:, :, 1])
    assert abs(np.corrcoef(colour[:, :, 0].ravel(), colour[:, :, 1].ravel())[0, 1]) < 0.05
    assert float(colour.std()) == pytest.approx(float(mono.std()), rel=0.05)


def test_strength_zero_returns_the_frame_and_dtypes_are_kept():
    frame = flat()
    assert add_grain_to_frame(frame, strength=0, seed=1, frame=2) is frame
    wide = flat(value=32768, dtype=np.uint16)
    out = add_grain_to_frame(wide, strength=40, seed=1, frame=2)
    assert out.dtype == np.uint16 and float(out.astype(np.float32).std()) > 1000
    unit = np.full((16, 16, 3), 0.5, dtype=np.float32)
    out = add_grain_to_frame(unit, strength=40, seed=1, frame=2)
    assert out.dtype == np.float32 and 0.0 <= out.min() and out.max() <= 1.0
    assert float(out.std()) == pytest.approx(0.04, rel=0.1)


def test_a_photo_keeps_the_pattern_it_had_before_video_grain_existed():
    pixels = torch.full((3, 40, 50), 0.5)
    expected = pixels.clone()
    generator = np.random.default_rng(7)
    for top in range(0, 40, 256):
        rows = min(256, 40 - top)
        noise = torch.from_numpy(generator.standard_normal((rows, 50), dtype=np.float32))
        expected[:, top : top + rows, :].add_(noise.mul_(0.04)).clamp_(0.0, 1.0)
    assert torch.equal(add_grain(pixels, strength=40, seed=7), expected)


def test_a_photo_takes_size_and_colour_too():
    pixels = torch.full((3, 40, 50), 0.5)
    mono = add_grain(pixels, strength=40, seed=7, size=2.0) - pixels
    assert torch.equal(mono[0], mono[1])
    colour = add_grain(pixels, strength=40, seed=7, colour=True) - pixels
    assert not torch.equal(colour[0], colour[1])


def _write_clip(path, count=6, height=48, width=64):
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=12)
        stream.height, stream.width, stream.pix_fmt = height, width, "yuv444p"
        for _ in range(count):
            for packet in stream.encode(
                av.VideoFrame.from_ndarray(flat(height, width), format="rgb24")
            ):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


class _NoModels:
    def load(self, *_args):
        raise AssertionError("no model is loaded for a model-less step")

    def release(self):
        pass


def _config(tmp_path, **kwargs):
    return VideoJobConfig(
        video_path=str(tmp_path / "in.mkv"),
        model_path="",
        output_video_path=str(tmp_path / "out.mkv"),
        model_info=None,
        device_str="cpu",
        precision_str="fp32",
        tile_size=64,
        halo=0,
        safe_memory=False,
        container="mkv",
        video_codec="ffv1",
        output_scale=1,
        **kwargs,
    )


def test_a_video_job_adds_a_new_pattern_to_every_frame_it_writes(tmp_path):
    _write_clip(tmp_path / "in.mkv")
    stage = VideoFixStage("", None, step_id="grain", params={"strength": 40, "seed": 3})
    result = run_video_job(
        _config(tmp_path, postprocess_stages=(stage,)),
        InferenceEngine(_NoModels()),
        threading.Event(),
    )
    assert result.frames_processed == 6
    frames = [
        f.rgb.astype(np.float32) - FLAT for f in decode_timed_frames(str(tmp_path / "out.mkv"))
    ]
    assert len(frames) == 6
    assert all(f.std() == pytest.approx(10.2, rel=0.06) for f in frames)
    assert not any(np.array_equal(a, b) for a, b in zip(frames, frames[1:], strict=False))
    assert abs(np.corrcoef(frames[0][..., 1].ravel(), frames[1][..., 1].ravel())[0, 1]) < 0.05


def test_grain_numbers_the_frames_the_job_writes_from_zero(tmp_path, monkeypatch):
    from localsr.core import video_chain

    seen: list[int] = []
    real = video_chain.add_grain_to_frame

    def record(rgb, **kwargs):
        seen.append(kwargs["frame"])
        return real(rgb, **kwargs)

    monkeypatch.setattr(video_chain, "add_grain_to_frame", record)
    _write_clip(tmp_path / "in.mkv", count=4)
    stage = VideoFixStage("", None, step_id="grain", params={"strength": 10})
    config = _config(tmp_path, postprocess_stages=(stage,))
    run_video_job(config, InferenceEngine(_NoModels()), threading.Event())
    assert seen == [0, 1, 2, 3]


def test_the_worker_hands_a_step_after_the_main_model_to_the_job(tmp_path, monkeypatch):
    from localsr.worker import server as server_module
    from localsr.worker.server import WorkerServer

    _write_clip(tmp_path / "in.mkv", count=2)
    model_file = tmp_path / "up.pth"
    model_file.write_bytes(b"model")
    captured: dict = {}

    def fake_run(config, **_kwargs):
        captured["config"] = config
        raise InterruptedError("stop after the config is built")

    monkeypatch.setattr(server_module, "run_video_job", fake_run)
    monkeypatch.setattr(server_module, "send_message", lambda *_a, **_k: None)
    server = WorkerServer()
    server.engine = InferenceEngine(SimpleNamespace(load=lambda *a: None, release=lambda: None))
    server.model_adapter = SimpleNamespace(
        inspect=lambda path: SimpleNamespace(
            scale=2, in_channels=3, out_channels=3, architecture="Test"
        ),
        status_callback=None,
        cancel_event=None,
    )
    server._run_video_job(
        "grain-video",
        {
            "video_path": str(tmp_path / "in.mkv"),
            "model_path": str(model_file),
            "output_video_path": str(tmp_path / "out.mkv"),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "output_scale": 2,
            "preview_enabled": False,
            "stages": [
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": "up",
                    "model_path": str(model_file),
                },
                {"step": "grain", "params": {"strength": 30, "size": 2.0, "seed": 9}},
            ],
        },
    )
    config = captured["config"]
    assert [s.step_id for s in config.postprocess_stages] == ["grain"]
    assert config.postprocess_stages[0].params == {"strength": 30, "size": 2.0, "seed": 9}
    assert not config.preprocess_stages
