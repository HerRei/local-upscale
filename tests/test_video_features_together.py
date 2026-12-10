"""The video steps and delivery options that were built apart, run together."""

import threading
from fractions import Fraction

import av
import numpy as np
import pytest
from test_video_sdr_to_hdr import quiet_worker as quiet_worker  # noqa: F401
from test_video_sdr_to_hdr import run_job

from localsr.core.grain import add_grain_to_frame
from localsr.core.hdr import hdr_to_linear_nits
from localsr.core.sdr_to_hdr import SdrToHdr
from localsr.core.sharpen_steps import FrameFilter
from localsr.core.video_io import decode_timed_frames

FINISH = [{"kind": "sharpen", "step": "sharpen", "params": {"strength": 1.0}}]


def edge_clip(path, frames=3):
    """A lossless clip with a hard edge and a little noise, which Natural sharpen changes."""
    rng = np.random.default_rng(1)
    with av.open(str(path), "w") as container:
        stream = container.add_stream("ffv1", rate=24)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        for index in range(frames):
            pixels = np.full((48, 64, 3), 60, np.uint8)
            pixels[:, 32:] = 190
            pixels = np.clip(pixels.astype(int) + rng.integers(-3, 4, pixels.shape), 0, 255)
            frame = av.VideoFrame.from_ndarray(pixels.astype(np.uint8), format="rgb24")
            frame = frame.reformat(format="yuv420p")
            frame.pts, frame.time_base = index, Fraction(1, 24)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    return path


def written_frames(path):
    with av.open(str(path)) as container:
        return list(container.decode(container.streams.video[0]))


def job(source, output, stages, **extra):
    import localsr.worker.server as server_module

    server_module.send_message = lambda message: None
    server_module.WorkerServer()._run_video_job(
        "together",
        {
            "video_path": str(source),
            "model_path": "",
            "output_video_path": str(output),
            "device": "cpu",
            "precision": "fp32",
            "tile_size": 64,
            "halo": 4,
            "safe_memory": False,
            "output_scale": 1,
            "video_codec": "ffv1",
            "container": "mkv",
            "stages": stages,
            **extra,
        },
    )


def test_the_finish_steps_run_on_the_float_frames_of_a_ten_bit_sdr_export(tmp_path):
    source = edge_clip(tmp_path / "in.mkv")
    output = tmp_path / "out.mkv"
    job(source, output, FINISH, video_bit_depth=10)
    frames = written_frames(output)
    assert len(frames) == 3 and frames[0].format.name.endswith("10le")


def test_sdr_to_hdr_writes_hdr_when_the_ten_bit_sdr_option_is_also_set(tmp_path):
    source = edge_clip(tmp_path / "in.mkv")
    output = tmp_path / "out.mkv"
    job(
        source,
        output,
        [*FINISH, {"step": "sdr_to_hdr", "params": {"format": "pq"}}],
        video_bit_depth=10,
    )
    frames = written_frames(output)
    assert len(frames) == 3 and frames[0].color_trc == 16


def test_sdr_to_hdr_comes_after_the_finish_steps_on_the_same_frames(tmp_path):
    source = edge_clip(tmp_path / "in.mkv")
    both = tmp_path / "both.mkv"
    grain = {"kind": "grain", "step": "grain", "params": {"strength": 30, "seed": 5}}
    job(
        source,
        both,
        [{"step": "sdr_to_hdr", "params": {"format": "pq", "strength": 0.5}}, grain, *FINISH],
    )
    expected_filter = FrameFilter("sharpen", {"strength": 1.0})
    converter = SdrToHdr("pq", 0.5)
    for number, (original, written) in enumerate(
        zip(decode_timed_frames(str(source)), written_frames(both), strict=True)
    ):
        signal = written.to_ndarray(
            format="gbrpf32le", src_colorspace="BT2020", dst_colorspace="BT2020"
        )
        rgb = np.stack([signal[2], signal[0], signal[1]], axis=-1)
        decoded = hdr_to_linear_nits(rgb, 16).mean(axis=(0, 1))
        finished = add_grain_to_frame(
            expected_filter(original.rgb), strength=30, seed=5, frame=number, size=1.0, colour=False
        )
        assert not np.array_equal(finished, expected_filter(original.rgb))
        expected = converter.display_light(finished).double().numpy().mean(axis=(0, 1))
        np.testing.assert_allclose(decoded, expected, rtol=0.08, atol=0.5)


@pytest.mark.parametrize(
    "codec,container,extra",
    [("prores_hq", "mov", {}), ("png16", "sequence", {})],
)
def test_sdr_to_hdr_refuses_an_sdr_only_delivery_before_any_frame(
    tmp_path, codec, container, extra
):
    source = edge_clip(tmp_path / "in.mkv", frames=2)
    with pytest.raises(Exception, match="SDR") as refused:
        run_job(source, tmp_path / f"out.{container}", codec, container, **extra)
    assert "not selected" not in str(refused.value)
    assert not (tmp_path / f"out.{container}").exists()


@pytest.mark.parametrize(
    "codec,container", [("prores_hq", "mov"), ("png16", "sequence"), ("h264", "mp4")]
)
def test_the_sdr_only_refusal_does_not_depend_on_the_computer_s_ffmpeg(
    tmp_path, monkeypatch, codec, container
):
    """Whether a platform can write the format at all is checked after, so the reason the
    user reads is the same on every computer (Windows has no system encoder and no FFmpeg
    selected)."""
    import localsr.core.media_bridge as media_bridge

    def no_ffmpeg(*_args, **_kwargs):
        raise ValueError(
            f"{codec.upper()} export uses the FFmpeg installed on this computer, "
            "which is not selected."
        )

    monkeypatch.setattr(media_bridge, "validate_export", no_ffmpeg)
    source = edge_clip(tmp_path / "in.mkv", frames=2)
    with pytest.raises(Exception, match="SDR") as refused:
        run_job(source, tmp_path / f"out.{container}", codec, container)
    assert "not selected" not in str(refused.value)


def test_film_grain_is_heavier_in_pq_than_in_sdr_at_the_same_strength():
    """Why Film grain refuses HDR preservation: the grain is added to the signal, and a signal
    step is a far bigger step of light in PQ than in the SDR gamma (measured at mid-grey: about
    twice the relative noise at strength 20, four times at 100), so the same strength would not
    look the same."""
    from localsr.core.hdr import hdr_to_linear_nits

    def relative_noise(strength, linear):
        flat = np.full((128, 128, 3), 0.5, np.float32)
        grained = add_grain_to_frame(flat, strength=strength, seed=1, frame=0)
        before, after = linear(flat), linear(grained)
        return float((after - before).std() / before.mean())

    for strength, at_least in ((20, 1.8), (100, 3.0)):
        sdr = relative_noise(strength, lambda a: np.clip(a, 0, 1) ** 2.4 * 100)
        pq = relative_noise(strength, lambda a: hdr_to_linear_nits(a, 16))
        assert pq > at_least * sdr


@pytest.mark.parametrize("transfer", [16, 18])
def test_a_video_job_refuses_film_grain_with_hdr_preservation(tmp_path, transfer):
    from test_hdr import make_hdr

    from localsr.core.video_pipeline import VideoFixStage, VideoJobConfig, run_video_job

    config = VideoJobConfig(
        video_path=str(make_hdr(tmp_path / "hdr.mkv", transfer)),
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
        hdr_mode="preserve",
        postprocess_stages=(VideoFixStage("", None, step_id="grain"),),
    )
    with pytest.raises(ValueError, match="Film grain is not yet supported with HDR preservation"):
        run_video_job(config, object(), threading.Event())  # type: ignore[arg-type]
    assert not (tmp_path / "out.mkv").exists()
