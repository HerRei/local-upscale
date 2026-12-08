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
    assert config.av1_film_grain is False


def _parse_obu_units(data: bytes) -> list[tuple[int, bytes]]:
    index = 0
    units: list[tuple[int, bytes]] = []
    while index < len(data):
        header = data[index]
        index += 1
        obu_type = (header >> 3) & 0xF
        extension = (header >> 2) & 1
        has_size = (header >> 1) & 1
        if extension:
            index += 1
        if has_size:
            size = 0
            shift = 0
            while True:
                byte = data[index]
                index += 1
                size |= (byte & 0x7F) << shift
                if not (byte & 0x80):
                    break
                shift += 7
            payload = data[index : index + size]
            index += size
        else:
            payload = data[index:]
            index = len(data)
        units.append((obu_type, payload))
    return units


class _BitReader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.bit = 0

    def u(self, count: int) -> int:
        value = 0
        for _ in range(count):
            byte_index = self.bit >> 3
            bit_index = 7 - (self.bit & 7)
            bit = (self.data[byte_index] >> bit_index) & 1 if byte_index < len(self.data) else 0
            value = (value << 1) | bit
            self.bit += 1
        return value

    def uvlc(self) -> int:
        leading_zeros = 0
        while self.u(1) == 0:
            leading_zeros += 1
            if leading_zeros >= 32:
                return (1 << 32) - 1
        if leading_zeros == 0:
            return 0
        return ((1 << leading_zeros) - 1) + self.u(leading_zeros)


def _sequence_header_film_grain_present(payload: bytes) -> bool:
    """Parse ``film_grain_params_present`` from an AV1 Sequence Header OBU (spec 5.5.1)."""
    reader = _BitReader(payload)
    seq_profile = reader.u(3)
    reader.u(1)  # still_picture
    reduced = reader.u(1)
    if reduced:
        reader.u(5)
    else:
        if reader.u(1):  # timing_info_present_flag
            reader.u(32)
            reader.u(32)
            if reader.u(1):  # equal_picture_interval
                reader.uvlc()
            decoder_model_info = reader.u(1)
            if decoder_model_info:
                buffer_delay_length_minus_1 = reader.u(5)
                reader.u(32)
                reader.u(5)
                reader.u(5)
        else:
            decoder_model_info = 0
        initial_display_delay = reader.u(1)
        operating_points_cnt_minus_1 = reader.u(5)
        for _ in range(operating_points_cnt_minus_1 + 1):
            reader.u(12)
            seq_level_idx = reader.u(5)
            if seq_level_idx > 7:
                reader.u(1)
            if decoder_model_info and reader.u(1):
                reader.u(buffer_delay_length_minus_1 + 1)
                reader.u(buffer_delay_length_minus_1 + 1)
                reader.u(1)
            if initial_display_delay and reader.u(1):
                reader.u(4)
    width_bits = reader.u(4) + 1
    height_bits = reader.u(4) + 1
    reader.u(width_bits)
    reader.u(height_bits)
    if not reduced and reader.u(1):
        reader.u(4)
        reader.u(3)
    reader.u(3)  # superblock, filter_intra, intra_edge_filter
    if not reduced:
        reader.u(4)  # interintra, masked, warped, dual_filter
        enable_order_hint = reader.u(1)
        if enable_order_hint:
            reader.u(2)
        seq_choose_screen = reader.u(1)
        force_screen = 2 if seq_choose_screen else reader.u(1)
        if force_screen > 0 and not reader.u(1):
            reader.u(1)
        if enable_order_hint:
            reader.u(3)
    reader.u(3)  # superres, cdef, restoration
    high_bitdepth = reader.u(1)
    if seq_profile == 2 and high_bitdepth:
        reader.u(1)
    mono_chrome = 0 if seq_profile == 1 else reader.u(1)
    if reader.u(1):  # color_description_present_flag
        cp = reader.u(8)
        tc = reader.u(8)
        mc = reader.u(8)
    else:
        cp, tc, mc = 2, 2, 2
    if mono_chrome:
        reader.u(1)
    elif not (cp == 1 and tc == 13 and mc == 0):
        reader.u(1)  # color_range
        if seq_profile == 0:
            subsampling_x, subsampling_y = 1, 1
        elif seq_profile == 1:
            subsampling_x, subsampling_y = 0, 0
        elif not high_bitdepth:
            subsampling_x, subsampling_y = 1, 0
        else:
            subsampling_x = reader.u(1)
            subsampling_y = reader.u(1) if subsampling_x else 0
        if subsampling_x and subsampling_y:
            reader.u(2)
        reader.u(1)  # separate_uv_delta_q
    return bool(reader.u(1))


def _av1_sequence_film_grain_flags(path) -> list[bool]:
    flags: list[bool] = []
    with av.open(str(path), mode="r") as container:
        stream = container.streams.video[0]
        extradata = bytes(stream.codec_context.extradata or b"")
        sources = ([extradata[4:]] if len(extradata) > 4 else []) + [
            bytes(packet) for packet in container.demux(stream) if packet.size > 0
        ]
        for chunk in sources:
            for obu_type, payload in _parse_obu_units(chunk):
                if obu_type == 1:
                    flags.append(_sequence_header_film_grain_present(payload))
    return flags


def _decode_av1_with_filmgrain_option(path, *, filmgrain: bool) -> list[np.ndarray]:
    frames: list[np.ndarray] = []
    with av.open(str(path), mode="r") as container:
        stream = container.streams.video[0]
        codec = av.Codec("libdav1d", "r").create()
        codec.options = {"filmgrain": "1" if filmgrain else "0"}
        codec.extradata = stream.codec_context.extradata
        for packet in container.demux(stream):
            if packet.size == 0:
                continue
            for frame in codec.decode(packet):
                frames.append(frame.to_ndarray(format="rgb24"))
        for frame in codec.decode(None):
            frames.append(frame.to_ndarray(format="rgb24"))
    return frames


def _write_textured_clip(path, count=12, height=256, width=256):
    yy, xx = np.mgrid[0:height, 0:width].astype(np.float32)
    base = np.zeros((height, width, 3), dtype=np.uint8)
    base[..., 0] = np.clip(40 + 160 * (yy / height), 0, 255).astype(np.uint8)
    base[..., 1] = np.clip(40 + 160 * (xx / width), 0, 255).astype(np.uint8)
    base[..., 2] = np.clip(100 + 60 * np.sin(xx / 24.0) * np.cos(yy / 24.0), 0, 255).astype(
        np.uint8
    )
    with av.open(str(path), mode="w", format="matroska") as container:
        stream = container.add_stream("ffv1", rate=24)
        stream.height, stream.width, stream.pix_fmt = height, width, "yuv444p"
        for i in range(count):
            frame = base.copy()
            cx = 32 + (i * 12) % (width - 96)
            frame[80:160, cx : cx + 64] = [200, 120, 80]
            for packet in stream.encode(av.VideoFrame.from_ndarray(frame, format="rgb24")):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


def test_encode_spec_sets_svtav1_film_grain_params_only_when_enabled():
    from localsr.core.media_codecs import av1_film_grain_level, encode_spec

    assert av1_film_grain_level(0) == 0
    assert av1_film_grain_level(25) == 25
    assert av1_film_grain_level(80) == 50

    default_spec = encode_spec("av1")
    assert "svtav1-params" not in default_spec.options

    fgs_spec = encode_spec("av1", threads=4, av1_film_grain=25)
    assert fgs_spec.options["svtav1-params"] == "lp=4:film-grain=25:film-grain-denoise=1"

    clamped_spec = encode_spec("av1", av1_film_grain=90)
    assert clamped_spec.options["svtav1-params"] == "film-grain=50:film-grain-denoise=1"

    assert "svtav1-params" not in encode_spec("av1", fast=True, av1_film_grain=25).options
    assert "svtav1-params" not in encode_spec("vp9", av1_film_grain=25).options


def test_av1_film_grain_synthesis_writes_sequence_params_and_saves_bitrate(tmp_path):
    from localsr.core.media_codecs import AV1_FILM_GRAIN_FEATURE
    from localsr.worker.server import _engine_features

    assert AV1_FILM_GRAIN_FEATURE in _engine_features([])

    # One second at crf=14 preserves the baked grain in the bitstream (~129 KB vs ~14 KB
    # with synthesis); on a 12-frame crf=18 clip SVT-AV1 quantizes most grain away so
    # both files collapse to ~4.8 KB and container/encoder variance flips the comparison.
    _write_textured_clip(tmp_path / "in.mkv", count=24)
    grain_stage = VideoFixStage("", None, step_id="grain", params={"strength": 25, "seed": 3})

    pixel_out = tmp_path / "pixel.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(tmp_path / "in.mkv"),
            model_path="",
            output_video_path=str(pixel_out),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=256,
            halo=0,
            safe_memory=False,
            container="mp4",
            video_codec="av1",
            crf=14,
            output_scale=1,
            postprocess_stages=(grain_stage,),
        ),
        InferenceEngine(_NoModels()),
        threading.Event(),
    )
    pixel_flags = _av1_sequence_film_grain_flags(pixel_out)
    assert pixel_flags and not any(pixel_flags)

    fgs_out = tmp_path / "fgs.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(tmp_path / "in.mkv"),
            model_path="",
            output_video_path=str(fgs_out),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=256,
            halo=0,
            safe_memory=False,
            container="mp4",
            video_codec="av1",
            crf=14,
            output_scale=1,
            postprocess_stages=(grain_stage,),
            av1_film_grain=True,
        ),
        InferenceEngine(_NoModels()),
        threading.Event(),
    )
    fgs_flags = _av1_sequence_film_grain_flags(fgs_out)
    assert fgs_flags and all(fgs_flags)

    with_grain = _decode_av1_with_filmgrain_option(fgs_out, filmgrain=True)
    without_grain = _decode_av1_with_filmgrain_option(fgs_out, filmgrain=False)
    assert len(with_grain) == len(without_grain) == 24
    synth_diff = float(
        np.mean(
            [
                np.std(a.astype(np.float32) - b.astype(np.float32))
                for a, b in zip(with_grain, without_grain, strict=True)
            ]
        )
    )
    assert synth_diff > 1.0
    assert fgs_out.stat().st_size < pixel_out.stat().st_size * 0.5

    # Without the Film grain step ticked, av1_film_grain=True does not emit grain params.
    no_step_out = tmp_path / "no_step.mp4"
    run_video_job(
        VideoJobConfig(
            video_path=str(tmp_path / "in.mkv"),
            model_path="",
            output_video_path=str(no_step_out),
            model_info=None,
            device_str="cpu",
            precision_str="fp32",
            tile_size=256,
            halo=0,
            safe_memory=False,
            container="mp4",
            video_codec="av1",
            crf=14,
            output_scale=1,
            av1_film_grain=True,
        ),
        InferenceEngine(_NoModels()),
        threading.Event(),
    )
    no_step_flags = _av1_sequence_film_grain_flags(no_step_out)
    assert no_step_flags and not any(no_step_flags)


def test_worker_forwards_av1_film_grain_to_video_job_config(tmp_path, monkeypatch):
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
        "grain-av1",
        {
            "video_path": str(tmp_path / "in.mkv"),
            "model_path": str(model_file),
            "output_video_path": str(tmp_path / "out.mp4"),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "output_scale": 2,
            "video_codec": "av1",
            "av1_film_grain": True,
            "preview_enabled": False,
            "stages": [
                {
                    "kind": "upscale",
                    "role": "primary",
                    "model_id": "up",
                    "model_path": str(model_file),
                },
                {"step": "grain", "params": {"strength": 25}},
            ],
        },
    )
    assert captured["config"].av1_film_grain is True
