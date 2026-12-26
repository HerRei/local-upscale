"""Kandinsky ImageSR's memory savers (lowmem.py) keep the resident pipeline's arithmetic."""

from __future__ import annotations

import numpy as np
import pytest
import torch

from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr import lowmem
from localsr.image_models.kandinsky_sr.transformer import (
    KandinskyImageSRBakedTransformer,
    TransformerConfig,
)

TINY = TransformerConfig(
    time_dim=16, model_dim=32, ff_dim=64, num_visual_blocks=3, axes_dims=(4, 6, 6),
    baked_latent_size=8,
)  # fmt: skip


def tiny_transformer(seed: int = 0, q8: bool = False, dtype=torch.float32):
    torch.manual_seed(seed)
    model = KandinskyImageSRBakedTransformer(TINY)
    with torch.no_grad():
        for parameter in model.parameters():
            parameter.normal_(0.0, 0.05)
        for name, buffer in model.named_buffers():
            if "table" in name:
                buffer.normal_(0.0, 0.05)
    if q8:
        generator = torch.Generator().manual_seed(seed)
        for name, module in list(model.named_modules()):
            if isinstance(module, torch.nn.Linear) and name.startswith("visual_transformer_blocks"):
                layer = E.Q8Linear(module.in_features, module.out_features, dtype)
                layer.qweight = torch.randint(
                    -127, 128, (module.out_features, module.in_features), dtype=torch.int8,
                    generator=generator,
                )  # fmt: skip
                layer.scales = (
                    torch.rand(module.out_features, module.in_features // 32, generator=generator)
                    * 1e-3
                ).half()
                layer.bias = module.bias
                parent, _, child = name.rpartition(".")
                setattr(model.get_submodule(parent), child, layer)
    return model.eval()


def tiny_vae(channels=(8, 16, 16, 16)):
    from diffusers.models.autoencoders.autoencoder_kl import AutoencoderKL

    torch.manual_seed(1)
    return AutoencoderKL(
        in_channels=3,
        out_channels=3,
        down_block_types=["DownEncoderBlock2D"] * 4,
        up_block_types=["UpDecoderBlock2D"] * 4,
        block_out_channels=list(channels),
        layers_per_block=1,
        latent_channels=16,
        norm_num_groups=4,
        use_quant_conv=False,
        use_post_quant_conv=False,
    ).eval()


def test_plans_parse_and_the_empty_plan_is_resident():
    plan = lowmem.LowMemoryPlan.parse("stream, attn:1024,vae:128,direct")
    assert plan == lowmem.LowMemoryPlan(True, 1024, 128, True)
    assert lowmem.LowMemoryPlan.parse("").is_resident
    assert lowmem.LowMemoryPlan.parse(None).is_resident
    with pytest.raises(ValueError, match="Unknown"):
        lowmem.LowMemoryPlan.parse("flash")


@pytest.mark.parametrize("dtype", [torch.bfloat16, torch.float16, torch.float32])
def test_direct_q8_expansion_is_the_same_weight(dtype):
    generator = torch.Generator().manual_seed(3)
    layer = E.Q8Linear(256, 48, dtype)
    layer.qweight = torch.randint(-128, 128, (48, 256), dtype=torch.int8, generator=generator)
    # Scales over the FP16 range, subnormals included.
    exponents = torch.randint(-24, 4, (48, 8), generator=generator).float()
    layer.scales = (torch.rand(48, 8, generator=generator) * 2.0**exponents).half()
    reference = layer.weight()
    layer.direct = True
    direct = layer.weight()
    assert direct.dtype == dtype
    assert torch.equal(direct.view(torch.int16 if dtype != torch.float32 else torch.int32),
                       reference.view(torch.int16 if dtype != torch.float32 else torch.int32))  # fmt: skip


def test_chunked_attention_gives_the_transformer_output():
    model = tiny_transformer(seed=4)
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([5])
    with torch.no_grad():
        whole = model(latent, index)
        lowmem.chunk_transformer_attention(model, 5)
        chunked = model(latent, index)
    assert torch.allclose(whole, chunked, atol=1e-6, rtol=0)
    with pytest.raises(ValueError, match="at least one"):
        lowmem.ChunkedKandinskyAttention(0)


@pytest.mark.parametrize("q8", [False, True])
def test_streamed_blocks_give_the_resident_output_bit_for_bit(q8):
    resident = tiny_transformer(seed=7, q8=q8)
    streamed = tiny_transformer(seed=7, q8=q8)
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([3])
    with torch.no_grad():
        expected = resident(latent, index)
        blocks = lowmem.stream_transformer_blocks(streamed, torch.device("cpu"), pin=False)
        assert isinstance(streamed.visual_transformer_blocks, lowmem.StreamedBlocks)
        assert len(blocks) == TINY.num_visual_blocks
        first = streamed(latent, index)
        second = streamed(latent, index)
    assert torch.equal(first, expected) and torch.equal(second, expected)
    per_tile = sum(
        t.numel() * t.element_size()
        for block in resident.visual_transformer_blocks
        for t in list(block.parameters()) + list(block.buffers())
    )
    assert blocks.copied_bytes == 2 * per_tile
    # Streaming twice is a no-op.
    assert lowmem.stream_transformer_blocks(streamed, torch.device("cpu")) is blocks


def test_blocks_of_different_shapes_are_not_streamed():
    model = tiny_transformer()
    model.visual_transformer_blocks[1].visual_modulation_table = torch.zeros(2, 3)
    with pytest.raises(ValueError, match="same tensors"):
        lowmem.StreamedBlocks(model.visual_transformer_blocks, torch.device("cpu"), pin=False)


@pytest.mark.parametrize("rows", [5, 8, 64])
@pytest.mark.parametrize("channels", [(8, 8, 8, 8), (8, 16, 16, 16)])
def test_banded_vae_matches_the_whole_vae(monkeypatch, rows, channels):
    monkeypatch.setattr(lowmem, "BAND_MIN_ROWS", 16)
    vae = tiny_vae(channels)
    pixels = torch.rand(1, 3, 64, 48) * 2 - 1
    with torch.no_grad():
        latent = vae.encode(pixels).latent_dist.mode()
        decoded = vae.decode(latent).sample
        lowmem.use_banded_vae(vae, rows)
        banded_latent = vae.encode(pixels).latent_dist.mode()
        banded = vae.decode(latent).sample
    assert torch.allclose(banded_latent, latent, atol=2e-5, rtol=0)
    assert torch.allclose(banded, decoded, atol=2e-5, rtol=0)


def test_banded_vae_under_autocast_is_as_close_to_fp32_as_the_whole_vae(monkeypatch):
    """In BF16 under autocast the banded VAE rounds where the whole one does: both stay as
    close to the FP32 decode."""
    monkeypatch.setattr(lowmem, "BAND_MIN_ROWS", 16)
    vae = tiny_vae()
    latent = torch.randn(1, 16, 8, 6)
    with torch.no_grad():
        reference = vae.decode(latent).sample
        low = vae.to(torch.bfloat16)
        with torch.autocast("cpu", dtype=torch.bfloat16):
            whole = low.decode(latent.bfloat16()).sample.float()
            lowmem.use_banded_vae(low, 8)
            banded = low.decode(latent.bfloat16()).sample.float()
    whole_error = (whole - reference).abs().mean()
    banded_error = (banded - reference).abs().mean()
    assert banded_error < 1.25 * whole_error
    assert (banded - whole).abs().mean() < whole_error


def test_too_thin_bands_are_refused():
    with pytest.raises(ValueError, match="at least 2"):
        lowmem.use_banded_vae(tiny_vae(), 1)


def test_a_planned_pipeline_runs_end_to_end_on_the_cpu(monkeypatch):
    monkeypatch.setattr(lowmem, "BAND_MIN_ROWS", 16)

    def pipeline():
        return E.KandinskyImageSR(
            tiny_transformer(seed=2, q8=True),
            tiny_vae(),
            torch.device("cpu"),
            torch.float32,
            torch.float32,
            tile_size=64,
        )

    image = torch.rand(3, 40, 56)
    rows_a, rows_b = [], []
    with torch.no_grad():
        pipeline().run(image, 2, 4, rows=lambda done: rows_a.append(done.pixels))
        planned = pipeline()
        lowmem.apply_plan(planned, lowmem.LowMemoryPlan.parse("stream,attn:7,vae:8,direct"))
        planned.run(image, 2, 4, rows=lambda done: rows_b.append(done.pixels))
    assert planned.low_memory.vae_band_rows == 8
    a, b = torch.cat(rows_a, 1), torch.cat(rows_b, 1)
    assert a.shape == b.shape == (3, 80, 112)
    assert np.allclose(a.numpy(), b.numpy(), atol=1e-4)


GIB = 2**30


@pytest.mark.parametrize(
    ("free_gib", "expected"),
    [
        (15.0, lowmem.LowMemoryPlan()),
        (8.0, lowmem.LowMemoryPlan()),
        # Streaming with the whole-tile VAE before any banded VAE (33-klm-rc bench.md: the bands
        # cost 38.6 dB against the resident tile with the real transformer).
        (7.5, lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)),
        (5.5, lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)),
        (3.5, lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)),
        (3.0, lowmem.LowMemoryPlan(True, 1024, 128, True)),
        (2.0, lowmem.LowMemoryPlan(True, 512, 64, True)),
    ],
)
def test_choose_plan_q8_ladder(free_gib, expected):
    plan, need = lowmem.choose_plan(
        int(free_gib * GIB), quantized=True, resident_peak_bytes=8 * GIB
    )
    assert plan == expected
    assert need <= free_gib * GIB


def test_choose_plan_refuses_below_the_smallest_plan():
    plan, need = lowmem.choose_plan(1 * GIB, quantized=True, resident_peak_bytes=8 * GIB)
    assert plan is None
    assert 1 * GIB < need < 2 * GIB


def test_choose_plan_bf16_bundle_streams_on_eight_gigabytes():
    plan, _ = lowmem.choose_plan(
        int(7.5 * GIB), quantized=False, resident_peak_bytes=int(11.5 * GIB)
    )
    assert plan is not None and plan.stream_blocks


def test_plan_ladder_needs_shrink():
    needs = [lowmem.plan_need_bytes(p, a, quantized=True) for p, a in lowmem.PLAN_LADDER]
    assert needs == sorted(needs, reverse=True)


def test_a_plan_reads_back_from_its_text():
    for plan, _ in lowmem.PLAN_LADDER:
        assert lowmem.LowMemoryPlan.parse(str(plan)) == plan
    assert str(lowmem.LowMemoryPlan()) == "resident"
    assert lowmem.LowMemoryPlan.parse("resident").is_resident
    every = lowmem.LowMemoryPlan(True, 512, 64, True, True)
    assert str(every) == "stream,attn:512,vae:64,direct,map"
    assert lowmem.LowMemoryPlan.parse(str(every)) == every


def test_the_ladder_on_each_device():
    assert lowmem.plan_ladder("cuda", quantized=True) == list(lowmem.PLAN_LADDER)
    # Nothing to stream into on the CPU: the unstreamed savers are its only smaller plan.
    cpu = lowmem.plan_ladder("cpu", quantized=True)
    assert cpu == list(lowmem.CPU_LADDER) and not any(plan.stream_blocks for plan, _ in cpu)
    # Apple GPUs stream a Q8 bundle from the mapped file (BF16 has no mapped loader) and step
    # down through decode-only banding (vaedec128), 64-row banding (small), and proactive
    # 512 px VAE tiling + staged VAE (tiled) for 8 GB Macs.
    mps = lowmem.plan_ladder("mps", quantized=True)
    assert [activations for _, activations in mps] == [
        "resident",
        "whole_vae",
        "vaedec128",
        "small",
        "tiled",
    ]
    assert [plan.mapped for plan, _ in mps] == [False, True, True, True, True]
    assert not any(plan.mapped for plan, _ in lowmem.plan_ladder("mps", quantized=False))


@pytest.mark.parametrize("quantized", [True, False])
def test_apple_gpu_needs_are_the_measured_caps_and_shrink(quantized):
    ladder = lowmem.plan_ladder("mps", quantized=quantized)
    needs = [
        lowmem.plan_need_bytes(p, a, quantized=quantized, device_kind="mps") for p, a in ladder
    ]
    assert needs == sorted(needs, reverse=True)
    if quantized:  # the measured M1 Pro caps across the 16 GB and 8 GB Mac tiers
        mib = 2**20
        assert needs[0] == 9737 * mib
        assert needs[1] == 6 * GIB
        assert needs[2] == int(4.5 * GIB)
        assert needs[3] == 4 * GIB
        assert needs[4] == int(3.5 * GIB)


def test_choose_plan_on_an_apple_gpu_uses_its_own_needs():
    plan, need = lowmem.choose_plan(int(9.6 * GIB), quantized=True, device_kind="mps")
    assert plan is not None and plan.is_resident and need == 9737 * 2**20
    plan, _ = lowmem.choose_plan(int(4.6 * GIB), quantized=True, device_kind="mps")
    assert plan == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        direct_q8=True,
        mapped=True,
        vae_decode_band_rows=128,
    )
    plan, _ = lowmem.choose_plan(4 * GIB, quantized=True, device_kind="mps")
    assert plan == lowmem.LowMemoryPlan(True, 512, 64, True, mapped=True)
    plan, _ = lowmem.choose_plan(int(3.6 * GIB), quantized=True, device_kind="mps")
    assert plan == lowmem.LowMemoryPlan(
        stream_blocks=True,
        attention_chunk=512,
        direct_q8=True,
        mapped=True,
        vae_tile=512,
        stage_vae=True,
    )
    assert lowmem.choose_plan(3 * GIB, quantized=True, device_kind="mps")[0] is None
    assert lowmem.choose_plan(7 * GIB, quantized=True, device_kind="cpu")[0] is None
    plan, _ = lowmem.choose_plan(8 * GIB, quantized=True, device_kind="cpu")
    assert plan == lowmem.LowMemoryPlan(attention_chunk=1024, vae_band_rows=128, direct_q8=True)


def _interleave(qweight: torch.Tensor, scales: torch.Tensor) -> torch.Tensor:
    """GGUF Q8_0 rows from separate int8 values and FP16 scales."""
    out, columns = qweight.shape
    blocks = torch.empty(out, columns // 32, 34, dtype=torch.uint8)
    blocks[..., :2] = scales.contiguous().view(torch.uint8).view(out, columns // 32, 2)
    blocks[..., 2:] = qweight.view(torch.uint8).view(out, columns // 32, 32)
    return blocks.view(out, -1)


@pytest.mark.parametrize("dtype", [torch.bfloat16, torch.float16, torch.float32])
def test_mapped_q8_layer_matches_q8_linear(dtype):
    generator = torch.Generator().manual_seed(4)
    q8 = E.Q8Linear(96, 8, dtype)
    q8.qweight = torch.randint(-127, 128, (8, 96), dtype=torch.int8, generator=generator)
    q8.scales = (torch.rand(8, 3, generator=generator) * 0.02).to(torch.float16)
    mapped = lowmem.MappedQ8Linear(96, 8, dtype, _interleave(q8.qweight, q8.scales))
    assert torch.equal(mapped.weight(), q8.weight())
    x = torch.randn(5, 96, dtype=dtype, generator=generator)
    assert torch.equal(mapped(x), q8(x))


def test_mapped_q8_layer_refuses_blocks_of_another_size():
    with pytest.raises(ValueError, match="do not match"):
        lowmem.MappedQ8Linear(64, 4, torch.float32, torch.zeros(4, 67, dtype=torch.uint8))


def test_mapped_gguf_loader_keeps_views_of_the_file_and_streams_the_same(tmp_path, monkeypatch):
    import gguf
    from test_kandinsky_sr import write_tiny_gguf

    path = tmp_path / "tiny.gguf"
    write_tiny_gguf(path, tiny_transformer(seed=9))
    copied = E.load_gguf_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    readers = []

    class Recording(gguf.GGUFReader):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            readers.append(self)

    monkeypatch.setattr(gguf, "GGUFReader", Recording)
    mapped = E.load_gguf_transformer(
        path, torch.device("cpu"), torch.float32, config=TINY, mapped=True
    )
    layers = [m for m in mapped.modules() if isinstance(m, lowmem.MappedQ8Linear)]
    assert len(layers) == 6 * TINY.num_visual_blocks + 2
    assert not any(isinstance(m, E.Q8Linear) for m in mapped.modules())
    # Every Q8 layer points into the file's mapping: no host copy was made.
    start = readers[0].data.ctypes.data
    end = start + readers[0].data.nbytes
    assert all(start <= layer.raw.data_ptr() < end for layer in layers)
    for layer in copied.modules():
        if isinstance(layer, E.Q8Linear):
            layer.direct = True
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([7])
    expected = copied(latent, index)
    assert torch.equal(mapped(latent, index), expected)
    lowmem.stream_transformer_blocks(mapped, torch.device("cpu"))
    assert torch.equal(mapped(latent, index), expected)


def test_mapped_loader_is_for_host_memory_only(tmp_path):
    with pytest.raises(ValueError, match="host memory"):
        E.load_gguf_transformer(
            tmp_path / "x.gguf", torch.device("meta"), torch.float32, mapped=True
        )


def test_plan_parses_map():
    assert lowmem.LowMemoryPlan.parse("stream,map").mapped


def test_q8_catalog_peak_vram_covers_measured_bf16_resident_floor():
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID

    gib = 2**30
    q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
    # T38: 4B Q8 BF16 resident peaked above 8.00 GiB even with GEMM=0 (8.07 GiB reserved /
    # 8.43 GiB KFD), so 8.0-8.5 GiB free native-BF16 cards must step down to whole_vae.
    assert q8.peak_vram_bytes >= int(8.8 * gib)
    plan_85, _ = lowmem.choose_plan(
        int(8.5 * gib),
        quantized=True,
        resident_peak_bytes=q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
        sdpa_kind="flash",
    )
    assert plan_85 == lowmem.LowMemoryPlan(stream_blocks=True, attention_chunk=1024, direct_q8=True)
    plan_88, need_88 = lowmem.choose_plan(
        q8.peak_vram_bytes,
        quantized=True,
        resident_peak_bytes=q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
        sdpa_kind="flash",
    )
    assert plan_88 == lowmem.LowMemoryPlan()
    assert need_88 == q8.peak_vram_bytes


def test_rocm_bf16_im2col_workspace_steps_down_resident_and_whole_vae(monkeypatch):
    from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID

    gib = 2**30
    q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
    monkeypatch.setattr(torch.version, "hip", "7.2.53211", raising=False)
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)

    # RX 9060 XT (gfx1200, native BF16, MIOpen FAST): resident peaked at 11.82 GiB reserved /
    # 12.32 GiB KFD (13.15 GiB multi-tile), whole_vae at 7.85 GiB reserved / 8.44 GiB card,
    # and savers (vae:128) at 2.72 GiB reserved.
    plan_16g, _ = lowmem.choose_plan(
        int(15.5 * gib),
        quantized=True,
        resident_peak_bytes=q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
    )
    assert plan_16g == lowmem.LowMemoryPlan()

    plan_10g, _ = lowmem.choose_plan(
        int(10.0 * gib),
        quantized=True,
        resident_peak_bytes=q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
    )
    assert plan_10g == lowmem.LowMemoryPlan(
        stream_blocks=True, attention_chunk=1024, direct_q8=True
    )

    plan_8g, _ = lowmem.choose_plan(
        int(8.0 * gib),
        quantized=True,
        resident_peak_bytes=q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
    )
    assert plan_8g == lowmem.LowMemoryPlan(
        stream_blocks=True, attention_chunk=1024, vae_band_rows=128, direct_q8=True
    )

    # With MIOPEN_DEBUG_CONV_GEMM=0 (gfx906 forced BF16), no 4.50 GiB im2col buffer is allocated.
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    plan_gemm0, _ = lowmem.choose_plan(
        int(9.0 * gib),
        quantized=True,
        resident_peak_bytes=q8.peak_vram_bytes,
        device_kind="cuda",
        compute_dtype="bf16",
    )
    assert plan_gemm0 == lowmem.LowMemoryPlan()
