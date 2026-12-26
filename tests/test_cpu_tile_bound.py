"""CPU video tiles sized by what the network's convolutions hold at once (GUI test R2 B2-02).

Real-ESRGAN x4 Anime (RRDB, 6 blocks) on a 320x180 video took the worker from 0.4 to 5.6 GB
on the CPU within seconds and the kernel killed it, while Photo S peaked at 1.1 GB. The
anime network upsamples by nearest neighbour and convolves at 4x the tile's size; a CPU
convolution unfolds its input (9 x 64 floats per output pixel for a 3x3 layer), so one
256 px tile needed about 2 GB per layer. Photo S (SPAN) convolves at the input size and
shuffles pixels at the end, so its tiles stay small.
"""

from __future__ import annotations

import threading

import pytest
import torch

from localsr.core.inference import (
    InferenceEngine,
    conv_bytes_per_input_pixel,
    cpu_tile_bound,
)

MIB = 1024**2


def _rrdb_6b():
    from spandrel.architectures.ESRGAN import ESRGAN

    return ESRGAN(in_nc=3, out_nc=3, num_filters=64, num_blocks=6, scale=4).eval()


def _span():
    from spandrel.architectures.SPAN import SPAN

    return SPAN(num_in_ch=3, num_out_ch=3, feature_channels=48, upscale=4).eval()


def test_the_anime_network_holds_about_45_kb_per_input_pixel():
    per_pixel = conv_bytes_per_input_pixel(_rrdb_6b(), 3)
    # conv_hr at 4x: (64 x 9 unfolded + 64 in + 64 out) floats on 16 output pixels.
    assert per_pixel == pytest.approx((64 * 9 + 64 + 64) * 4 * 16, rel=0.05)


def test_anime_tiles_shrink_on_the_cpu_and_photo_s_tiles_do_not():
    budget = 1400 * MIB
    anime = cpu_tile_bound(_rrdb_6b(), 3, halo=16, budget=budget)
    assert anime is not None and 64 <= anime <= 144 and anime % 16 == 0
    assert (anime + 32) ** 2 * conv_bytes_per_input_pixel(_rrdb_6b(), 3) <= budget
    span = cpu_tile_bound(_span(), 3, halo=16, budget=budget)
    assert span is None or span >= 512


def test_a_network_the_probe_cannot_run_keeps_its_tile():
    class Fixed(torch.nn.Module):
        def forward(self, x):
            raise RuntimeError("needs 64x64 input")

    assert cpu_tile_bound(Fixed(), 3, halo=16, budget=1400 * MIB) is None
    assert cpu_tile_bound(object(), 3, halo=16, budget=1400 * MIB) is None


def test_cpu_video_frames_use_the_bounded_tile(monkeypatch):
    from types import SimpleNamespace

    from localsr.core import inference

    engine = InferenceEngine(SimpleNamespace())
    network = _rrdb_6b()
    engine._loaded_models["anime"] = (network, torch.device("cpu"), torch.float32)
    engine._active_path = "anime"
    engine._loaded_device = torch.device("cpu")
    engine._loaded_precision = torch.float32
    monkeypatch.setattr(inference, "_cpu_tile_budget", lambda: 600 * MIB)
    sizes = []

    class Stop(Exception):
        pass

    def generate_tiles(width, height, tile_size, halo, scale):
        sizes.append(tile_size)
        raise Stop

    monkeypatch.setattr(inference, "generate_tiles", generate_tiles)
    info = SimpleNamespace(architecture="ESRGAN", scale=4, out_channels=3, in_channels=3)
    with pytest.raises(Stop):
        engine.process_frame(
            torch.zeros(3, 180, 320),
            info,
            tile_size=256,
            halo=16,
            cancel_event=threading.Event(),
            progress_callback=lambda *_: None,
            safe_memory=False,
        )
    bound = cpu_tile_bound(network, 3, halo=16, budget=600 * MIB)
    assert bound is not None and bound < 256 and sizes == [bound]


@pytest.mark.parametrize("available_gib", [1, 3])
def test_the_frozen_benchmark_keeps_its_tile_whatever_memory_is_free(
    monkeypatch, tmp_path, available_gib
):
    # Benchmark v4's heavy part (RealPLKSR) needs about 1.5 GB per 256 px tile by the bound's
    # estimate, so on a 7 GB Mac runner the bound cut it to 208 px and the golden output moved
    # by 2.4 (tolerance 0.25). A frozen score must not depend on the memory free at the time.
    import psutil

    from localsr.core import benchmark_v4, inference
    from localsr.core import benchmark_v4_spec as spec
    from localsr.core.model_adapter import ModelAdapter

    real = psutil.virtual_memory
    monkeypatch.setattr(
        psutil,
        "virtual_memory",
        lambda: real()._replace(available=available_gib * 1024**3),
    )
    sizes = []

    class Stop(Exception):
        pass

    def generate_tiles(width, height, tile_size, halo, scale):
        sizes.append(tile_size)
        raise Stop

    monkeypatch.setattr(inference, "generate_tiles", generate_tiles)
    path, ok = benchmark_v4.prepare_workload(spec.WORKLOAD_IDS["best"], tmp_path)
    assert ok
    adapter = ModelAdapter()
    engine = InferenceEngine(adapter)
    ctx = benchmark_v4.RunContext(
        engine=engine,
        model_adapter=adapter,
        cancel_event=threading.Event(),
        clock=lambda: 0.0,
        progress_callback=None,
        preview_callback=None,
        tile_callback=None,
        stage_count=1,
    )
    cpu = {"id": "cpu", "type": "cpu", "base_device_id": "cpu", "name": "CPU"}
    row, _ = benchmark_v4.run_part_on_device(
        ctx,
        part="best",
        path=path,
        model_info=adapter.inspect(str(path)),
        device_entry=cpu,
        slot=0,
        references=None,
    )
    # On this much memory the bound would cut the tile, so the check below is not vacuous.
    bound = cpu_tile_bound(
        engine.active_model, 3, halo=spec.HALO, budget=inference._cpu_tile_budget()
    )
    engine.release_model(str(path))
    assert bound is not None and bound < spec.SCENES[0].tile_size
    assert sizes == [spec.SCENES[0].tile_size], (sizes, row)
