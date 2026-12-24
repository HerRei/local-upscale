"""Kandinsky ImageSR 2.0 (Labs): tables, tiles, blending, loaders, admission and the photo job.

Every test runs on the CPU with a tiny transformer and VAE of the release's architecture; the
one test with the real bundle runs only when LOCALSR_KANDINSKY_BUNDLE names its directory.
"""

from __future__ import annotations

import hashlib
import math
import os
import threading
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from PIL import Image

from localsr.core import kandinsky_sr
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import NormalizedModelInfo
from localsr.core.model_catalog import (
    PHOTO_CATALOG_BY_ID,
    PHOTO_MODEL_CATALOG,
    ModelFile,
    ModelStore,
)
from localsr.core.pipeline import PipelineStageError, resolve_image_pipeline
from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr.tiling import edge_window, tile_positions
from localsr.image_models.kandinsky_sr.transformer import (
    BAKED_TIMESTEPS,
    KandinskyImageSRBakedTransformer,
    TransformerConfig,
)
from localsr.protocol.messages import JobCompleted, ProgressUpdate, TileUpdate
from localsr.worker.image_job import ImageJobRunner
from localsr.worker.request_validation import validate_image_job

TINY = TransformerConfig(
    time_dim=16, model_dim=32, ff_dim=64, num_visual_blocks=2, axes_dims=(4, 6, 6),
    baked_latent_size=8,
)  # fmt: skip
TINY_TILE = 64
Q8 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_q8"]
BF16 = PHOTO_CATALOG_BY_ID["kandinsky_imagesr_2_bf16"]
GIB = 1024**3


def tiny_transformer(seed: int = 0) -> KandinskyImageSRBakedTransformer:
    torch.manual_seed(seed)
    model = KandinskyImageSRBakedTransformer(TINY)
    with torch.no_grad():
        for parameter in model.parameters():
            parameter.normal_(0.0, 0.05)
        for name, buffer in model.named_buffers():
            if "table" in name:
                buffer.normal_(0.0, 0.05)
    return model.eval()


def tiny_vae():
    from diffusers.models.autoencoders.autoencoder_kl import AutoencoderKL

    torch.manual_seed(1)
    return AutoencoderKL(
        in_channels=3,
        out_channels=3,
        down_block_types=["DownEncoderBlock2D"] * 4,
        up_block_types=["UpDecoderBlock2D"] * 4,
        block_out_channels=[8, 8, 8, 8],
        layers_per_block=1,
        latent_channels=16,
        norm_num_groups=4,
        use_quant_conv=False,
        use_post_quant_conv=False,
    ).eval()


def tiny_pipeline() -> E.KandinskyImageSR:
    return E.KandinskyImageSR(
        tiny_transformer(),
        tiny_vae(),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        tile_size=TINY_TILE,
    )


class StubPipeline(E.KandinskyImageSR):
    """The real tile loop and blend; each tile's 'prediction' is its enlarged crop with an
    offset that differs per tile, so overlaps disagree and the weights decide the result."""

    def __init__(self, tile_size: int = TINY_TILE, fail_at: int = 0, error=None) -> None:
        nn_stub = torch.nn.Identity()
        super().__init__(
            nn_stub, nn_stub, torch.device("cpu"), torch.float32, torch.float32, tile_size=tile_size
        )
        self.transformer.timestep_index = lambda timestep: 0  # type: ignore[attr-defined]
        self.calls = 0
        self.fail_at = fail_at
        self.error = error

    def infer_tile(self, pixels, timestep, index):
        self.calls += 1
        if self.fail_at and self.calls == self.fail_at:
            raise self.error
        return (pixels * 0.8 + 0.1 * (self.calls % 3)).clamp(0, 1)


def reference_blend(image: torch.Tensor, factor: int, predict, tile: int) -> torch.Tensor:
    """kandinsky-image-sr 1.1.1 `__call__`: the whole output accumulated at once."""
    lq_tile = tile // factor
    stride = max(1, int(lq_tile * 0.75))
    padded = image.unsqueeze(0)
    pad_h, pad_w = max(0, lq_tile - padded.shape[2]), max(0, lq_tile - padded.shape[3])
    if pad_h or pad_w:
        padded = F.pad(padded, (0, pad_w, 0, pad_h), mode="replicate")
    tops = tile_positions(padded.shape[-2], lq_tile, stride)
    lefts = tile_positions(padded.shape[-1], lq_tile, stride)
    out_h, out_w = padded.shape[-2] * factor, padded.shape[-1] * factor
    accumulator = torch.zeros(1, 3, out_h, out_w)
    weights = torch.zeros(1, 1, out_h, out_w)
    for row, top in enumerate(tops):
        for col, left in enumerate(lefts):
            crop = padded[:, :, top : top + lq_tile, left : left + lq_tile]
            if factor != 1:
                crop = F.interpolate(crop, size=(tile, tile), mode="bicubic", align_corners=False)
            prediction = predict(crop.clamp(0, 1))
            wy = 0.5 - 0.5 * torch.cos(2 * math.pi * torch.arange(tile) / tile)
            wx = wy.clone()
            if row == 0:
                wy[: tile // 2] = 1.0
            if row == len(tops) - 1:
                wy[tile // 2 :] = 1.0
            if col == 0:
                wx[: tile // 2] = 1.0
            if col == len(lefts) - 1:
                wx[tile // 2 :] = 1.0
            window = (wy[:, None] * wx[None, :])[None, None]
            y, x = top * factor, left * factor
            accumulator[:, :, y : y + tile, x : x + tile] += prediction * window
            weights[:, :, y : y + tile, x : x + tile] += window
    result = accumulator / weights.clamp_min(1e-6)
    return result[0, :, : image.shape[1] * factor, : image.shape[2] * factor]


def run_collect(pipeline, image, factor, creativity=4, **kwargs):
    rows: list[tuple[int, torch.Tensor]] = []
    plan = pipeline.run(
        image, factor, creativity, rows=lambda done: rows.append((done.top, done.pixels)), **kwargs
    )
    return plan, rows


# ----- tables and geometry -------------------------------------------------------------------


def test_creativity_levels_are_baked_timesteps_and_level_four_is_the_release_default():
    for factor, values in E.CREATIVITY_TIMESTEPS.items():
        assert len(values) == E.CREATIVITY_LEVELS
        assert list(values) == sorted(values)
        for value in values:
            assert any(abs(value - baked) <= 1e-9 for baked in BAKED_TIMESTEPS), (factor, value)
    # model_index.json of the pinned release: one_step_t_by_factor.
    assert {factor: E.timestep_for(factor, 4) for factor in (1, 2, 4)} == {
        1: 0.05,
        2: 0.15,
        4: 0.244,
    }
    assert E.timestep_for(1, 0) == 0.005 and E.timestep_for(4, 8) == 0.38


@pytest.mark.parametrize("bad", [-1, 9, True, 4.0, "4", None])
def test_creativity_outside_zero_to_eight_is_refused(bad):
    with pytest.raises(ValueError, match="creativity"):
        E.timestep_for(2, bad)


@pytest.mark.parametrize(
    ("kind", "scale", "factor"),
    [("restore", None, 1), ("upscale", None, 4), ("upscale", 1, 1), ("upscale", 2, 2),
     ("upscale", 3, 4), ("upscale", 4, 4)],
)  # fmt: skip
def test_the_factor_is_the_smallest_mode_reaching_the_scale(kind, scale, factor):
    assert E.factor_for(kind, scale) == factor


def test_scales_above_four_are_refused():
    with pytest.raises(ValueError, match="up to 4x"):
        E.factor_for("upscale", 6)


@pytest.mark.parametrize("size", [(820, 1220), (864, 1160), (100, 80), (1024, 1024), (2000, 3001)])
@pytest.mark.parametrize("factor", [1, 2, 4])
def test_tile_plan_is_the_upstream_grid(size, factor):
    height, width = size
    plan = E.plan_tiles(height, width, factor)
    lq = 1024 // factor
    stride = int(lq * 0.75)
    assert plan.lq_tile == lq
    assert plan.tops == tuple(tile_positions(max(height, lq), lq, stride))
    assert plan.lefts == tuple(tile_positions(max(width, lq), lq, stride))
    assert plan.tops[-1] + lq == max(height, lq) and plan.lefts[-1] + lq == max(width, lq)
    assert (plan.output_height, plan.output_width) == (height * factor, width * factor)


def test_the_measured_photos_need_two_six_and_twenty_eight_tiles():
    assert [E.plan_tiles(820, 1220, factor).count for factor in (1, 2, 4)] == [2, 6, 28]


def test_edge_window_is_flat_towards_the_image_edges():
    inner = edge_window(8, first=False, last=False)
    assert inner[0] == 0 and torch.allclose(
        inner, 0.5 - 0.5 * torch.cos(math.pi * torch.arange(8) / 4)
    )
    assert torch.all(edge_window(8, first=True, last=False)[:4] == 1)
    assert torch.all(edge_window(8, first=False, last=True)[4:] == 1)


# ----- the tile loop and the row blend --------------------------------------------------------


@pytest.mark.parametrize("factor", [1, 2, 4])
@pytest.mark.parametrize("size", [(50, 70), (16, 16), (130, 41)])
def test_row_blend_matches_the_upstream_whole_canvas_blend(factor, size):
    torch.manual_seed(3)
    image = torch.rand(3, *size)
    pipeline = StubPipeline()
    plan, rows = run_collect(pipeline, image, factor)
    got = torch.cat([pixels for _, pixels in rows], dim=1)
    reference = StubPipeline()
    expected = reference_blend(image, factor, lambda crop: reference.infer_tile(crop, 0, 0)[0], 64)
    assert got.shape == expected.shape == (3, size[0] * factor, size[1] * factor)
    assert torch.allclose(got, expected, atol=1e-6)
    assert pipeline.calls == plan.count


def test_rows_come_top_to_bottom_without_gaps():
    plan, rows = run_collect(StubPipeline(), torch.rand(3, 130, 41), 4)
    top = 0
    for start, pixels in rows:
        assert start == top
        top += pixels.shape[1]
    assert top == plan.output_height
    assert len(rows) == len(plan.tops)


def test_identity_tiles_at_x1_give_the_photo_back():
    class Identity(StubPipeline):
        def infer_tile(self, pixels, timestep, index):
            return pixels

    image = torch.rand(3, 90, 150)
    _, rows = run_collect(Identity(), image, 1)
    assert torch.allclose(torch.cat([p for _, p in rows], dim=1), image, atol=1e-6)


def test_grey_photos_run_as_rgb():
    _, rows = run_collect(StubPipeline(), torch.rand(1, 40, 40), 2)
    assert rows[0][1].shape[0] == 3


def test_every_tile_reports_its_box_inside_the_output():
    boxes = []
    plan = StubPipeline().run(
        torch.rand(3, 50, 70), 2, 4, rows=lambda _done: None, tile_done=boxes.append
    )
    assert [box.index for box in boxes] == list(range(1, plan.count + 1))
    for box in boxes:
        assert box.total == plan.count
        assert 0 <= box.x and box.x + box.width <= plan.output_width
        assert 0 <= box.y and box.y + box.height <= plan.output_height
        assert tuple(box.pixels.shape) == (3, box.height, box.width)


def test_a_stop_ends_the_loop_before_the_next_tile():
    cancel = threading.Event()
    pipeline = StubPipeline()
    with pytest.raises(InterruptedError):
        pipeline.run(
            torch.rand(3, 50, 70),
            4,
            4,
            rows=lambda _done: None,
            tile_done=lambda _done: cancel.set(),
            cancel_event=cancel,
        )
    assert pipeline.calls == 1


def test_run_into_keeps_finished_rows_for_a_partial_save():
    cancel = threading.Event()
    target = np.zeros((3, 200, 280), dtype=np.uint8)
    seen = []

    def done(box, pixels, index, total):
        seen.append(index)
        if index == 7:
            cancel.set()

    with pytest.raises(InterruptedError) as stopped:
        kandinsky_sr.run_into(
            StubPipeline(), torch.rand(3, 50, 70), 4, 4, target,
            on_tile_done=done, cancel_event=cancel,
        )  # fmt: skip
    # Six tiles make a row; the seventh starts the second, so the first rows are final. They
    # come as one box per tile of that row: the status line counts the boxes as kept tiles.
    assert stopped.value.finished == [
        (0, 0, 48, 48), (48, 0, 48, 48), (96, 0, 48, 48),
        (144, 0, 48, 48), (192, 0, 24, 48), (216, 0, 64, 48),
    ]  # fmt: skip
    assert len(stopped.value.finished) == 6 and stopped.value.total == 24
    assert target[:, :48].any() and not target[:, 48:].any()


def test_sixteen_bit_outputs_get_sixteen_bit_rows():
    target = np.zeros((3, 40, 40), dtype=np.uint16)
    kandinsky_sr.run_into(StubPipeline(), torch.full((3, 20, 20), 0.5), 2, 4, target)
    assert target.max() > 255


# ----- the transformer and its loaders --------------------------------------------------------


def test_tiny_transformer_predicts_a_flow_of_the_latent_shape():
    model = tiny_transformer()
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([model.timestep_index(0.244)])
    out = model(latent, index)
    assert out.shape == latent.shape and torch.isfinite(out).all()
    other = model(latent, torch.tensor([model.timestep_index(0.05)]))
    assert not torch.allclose(out, other)


def test_transformer_refuses_unbaked_timesteps_batches_and_other_sizes():
    model = tiny_transformer()
    with pytest.raises(ValueError, match="not baked"):
        model.timestep_index(0.2)
    index = torch.tensor([0])
    with pytest.raises(ValueError, match="one tile"):
        model(torch.randn(2, 1, 8, 8, 16), index)
    with pytest.raises(ValueError, match="8x8"):
        model(torch.randn(1, 1, 16, 8, 16), index)


def test_safetensors_loader_rebuilds_the_model_exactly(tmp_path):
    from safetensors.torch import save_file

    original = tiny_transformer(seed=5)
    path = tmp_path / "transformer.safetensors"
    save_file({name: tensor.contiguous() for name, tensor in original.state_dict().items()}, path)
    loaded = E.load_safetensors_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([3])
    assert torch.equal(loaded(latent, index), original(latent, index))


def test_safetensors_loader_keeps_the_release_fp32_tensors_in_fp32(tmp_path):
    from safetensors.torch import save_file

    original = tiny_transformer()
    path = tmp_path / "transformer.safetensors"
    save_file({name: tensor.contiguous() for name, tensor in original.state_dict().items()}, path)
    loaded = E.load_safetensors_transformer(path, torch.device("cpu"), torch.bfloat16, config=TINY)
    dtypes = {name: tensor.dtype for name, tensor in loaded.state_dict().items()}
    assert dtypes["time_embed_table"] == torch.float32
    assert dtypes["visual_transformer_blocks.0.xattn_bias_table"] == torch.float32
    assert dtypes["out_layer.modulation.out_layer.weight"] == torch.float32
    assert dtypes["visual_transformer_blocks.0.visual_modulation_table"] == torch.bfloat16
    assert dtypes["visual_transformer_blocks.1.feed_forward.in_layer.weight"] == torch.bfloat16


def test_safetensors_loader_refuses_a_file_of_another_model(tmp_path):
    from safetensors.torch import save_file

    path = tmp_path / "other.safetensors"
    save_file({"visual_embeddings.in_layer.weight": torch.zeros(3, 3)}, path)
    with pytest.raises(ValueError, match="wrong shape"):
        E.load_safetensors_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    save_file({"something.else": torch.zeros(3)}, path)
    with pytest.raises(ValueError, match="unknown tensor"):
        E.load_safetensors_transformer(path, torch.device("cpu"), torch.float32, config=TINY)


def write_tiny_gguf(path: Path, model, *, architecture="kandinsky-imagesr", bias_first=True):
    """A GGUF like the release's: Q8_0 linear weights, F16 biases and tables, FP32 where the
    release keeps FP32. With ``bias_first`` every bias precedes its weight."""
    import gguf

    writer = gguf.GGUFWriter(str(path), architecture)
    state = model.state_dict()
    linears = {
        name for name, module in model.named_modules() if isinstance(module, torch.nn.Linear)
    }
    names = sorted(state, key=lambda name: (not name.endswith(".bias")) if bias_first else 0)
    dequantized = {}
    for name in names:
        tensor = state[name].float().numpy()
        owner = name.rpartition(".")[0]
        if name.endswith(".weight") and owner in linears and "modulation" not in name:
            quantized = gguf.quants.quantize(tensor, gguf.GGMLQuantizationType.Q8_0)
            writer.add_tensor(name, quantized, raw_dtype=gguf.GGMLQuantizationType.Q8_0)
            dequantized[name] = gguf.quants.dequantize(quantized, gguf.GGMLQuantizationType.Q8_0)
        elif E.keeps_fp32(name):
            writer.add_tensor(name, tensor.astype(np.float32))
            dequantized[name] = tensor
        else:
            writer.add_tensor(name, tensor.astype(np.float16))
            dequantized[name] = tensor.astype(np.float16).astype(np.float32)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()
    return dequantized


@pytest.mark.parametrize("bias_first", [True, False])
def test_gguf_loader_keeps_q8_blocks_and_matches_the_dequantized_model(tmp_path, bias_first):
    original = tiny_transformer(seed=9)
    path = tmp_path / "tiny.gguf"
    dequantized = write_tiny_gguf(path, original, bias_first=bias_first)
    loaded = E.load_gguf_transformer(path, torch.device("cpu"), torch.float32, config=TINY)
    layers = [module for module in loaded.modules() if isinstance(module, E.Q8Linear)]
    assert len(layers) == 6 * TINY.num_visual_blocks + 2  # attention, feed-forward, in and out
    assert all(layer.qweight.dtype == torch.int8 for layer in layers)
    reference = tiny_transformer(seed=9)
    reference.load_state_dict(
        {name: torch.from_numpy(np.asarray(v)) for name, v in dequantized.items()}
    )
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([7])
    assert torch.allclose(loaded(latent, index), reference(latent, index), atol=1e-5)


def test_gguf_loader_refuses_another_architecture(tmp_path):
    path = tmp_path / "other.gguf"
    write_tiny_gguf(path, tiny_transformer(), architecture="flux")
    with pytest.raises(ValueError, match="not a Kandinsky ImageSR GGUF"):
        E.load_gguf_transformer(path, torch.device("cpu"), torch.float32, config=TINY)


def test_q8_rows_of_the_wrong_size_are_refused():
    with pytest.raises(ValueError, match="does not match"):
        E.q8_blocks_to_tensors(np.zeros((4, 33), dtype=np.uint8), 4, 32)


def test_q8_linear_expands_exactly_what_gguf_dequantizes():
    import gguf

    weight = np.random.default_rng(2).standard_normal((16, 64)).astype(np.float32)
    quantized = gguf.quants.quantize(weight, gguf.GGMLQuantizationType.Q8_0)
    layer = E.Q8Linear(64, 16, torch.float32)
    layer.qweight, layer.scales = E.q8_blocks_to_tensors(quantized, 16, 64)
    expected = gguf.quants.dequantize(quantized, gguf.GGMLQuantizationType.Q8_0)
    assert torch.equal(layer.weight(), torch.from_numpy(expected))


def test_chunked_vae_attention_gives_the_same_picture():
    vae = tiny_vae()
    pixels = torch.rand(1, 3, 64, 64) * 2 - 1
    with torch.no_grad():
        whole = vae.decode(vae.encode(pixels).latent_dist.mode()).sample
        E.chunk_vae_attention(vae, chunk=7)
        chunked = vae.decode(vae.encode(pixels).latent_dist.mode()).sample
    assert torch.allclose(whole, chunked, atol=1e-5)
    with pytest.raises(ValueError, match="no text"):
        vae.decoder.mid_block.attentions[0](torch.rand(1, 8, 8, 8), encoder_hidden_states=1)


def test_a_vae_pass_that_runs_out_of_memory_is_done_again_in_vae_tiles():
    pipeline = tiny_pipeline()
    decode = pipeline.vae.decode
    seen = []

    def short_of_memory(*args, **kwargs):
        seen.append(pipeline.vae.use_tiling)
        if not pipeline.vae.use_tiling:
            raise RuntimeError("MPS backend out of memory (MPS allocated: 11 GB)")
        return decode(*args, **kwargs)

    pipeline.vae.decode = short_of_memory
    _, rows = run_collect(pipeline, torch.rand(3, 40, 56), 2, 4)
    assert pipeline.vae_tiled and pipeline.vae.use_tiling
    assert seen[:2] == [False, True] and all(seen[1:])
    assert torch.isfinite(torch.cat([pixels for _, pixels in rows], dim=1)).all()
    # Any other error is the job's.
    other = tiny_pipeline()
    other.vae.decode = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("broken"))
    with pytest.raises(RuntimeError, match="broken"):
        run_collect(other, torch.rand(3, 40, 56), 2, 4)
    assert not other.vae_tiled


def test_tiny_bundle_runs_end_to_end_on_the_cpu():
    image = torch.rand(3, 40, 56)
    plan, rows = run_collect(tiny_pipeline(), image, 2, 6)
    out = torch.cat([pixels for _, pixels in rows], dim=1)
    assert out.shape == (3, 80, 112) and torch.isfinite(out).all()
    assert plan.count == 4


# ----- admission, creativity, bundle checks ---------------------------------------------------


def test_a_gpu_only_model_on_another_device_is_not_pointed_at_the_cpu():
    assert Q8.gpu_only
    with pytest.raises(kandinsky_sr.KandinskyRefused) as refused:
        kandinsky_sr.admit(Q8, "directml:0", "auto", total_ram=32 * GIB)
    assert "runs on Apple, NVIDIA and AMD graphics." in str(refused.value)
    assert "CPU" not in str(refused.value)


def test_q8_runs_on_a_sixteen_gigabyte_mac_and_bf16_needs_more():
    admitted = kandinsky_sr.admit(Q8, "mps", "auto", total_ram=16 * GIB, mps_free=10 * GIB)
    assert admitted.device == torch.device("mps")
    assert admitted.compute_dtype == torch.bfloat16
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="at least 16 GB"):
        kandinsky_sr.admit(Q8, "mps", "auto", total_ram=8 * GIB, mps_free=6 * GIB)
    with pytest.raises(
        kandinsky_sr.KandinskyRefused, match=f"at least {BF16.min_unified_memory_gb}"
    ):
        kandinsky_sr.admit(BF16, "mps", "auto", total_ram=16 * GIB, mps_free=10 * GIB)


def test_a_gpu_needs_room_for_the_smallest_memory_plan():
    """Since the memory plans (lowmem.py) a GPU needs room for the smallest one, not the
    resident peak: a 10 GiB card runs BF16 by streaming its blocks."""
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="free graphics memory.*Q8"):
        kandinsky_sr.admit(BF16, "cuda:0", "auto", cuda_free=GIB, ram_free=16 * GIB, cuda_bf16=True)
    streamed = kandinsky_sr.admit(
        BF16, "cuda:0", "auto", cuda_free=10 * GIB, ram_free=16 * GIB, cuda_bf16=True
    )
    assert streamed.device == torch.device("cuda:0")
    admitted = kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=10 * GIB, cuda_bf16=True)
    assert admitted.compute_dtype == torch.bfloat16 and admitted.device == torch.device("cuda:0")
    older = kandinsky_sr.admit(
        Q8, "cuda", "auto", cuda_free=10 * GIB, ram_free=16 * GIB, cuda_bf16=False
    )
    # Kandinsky overflows in FP16, so CUDA without BF16 falls back to FP32.
    assert older.compute_dtype == torch.float32
    # The next photo of a batch: the engine holds the model, whose weights fill the GPU.
    again = kandinsky_sr.admit(
        BF16, "cuda:0", "auto", loaded_on=torch.device("cuda:0"), cuda_free=GIB, cuda_bf16=True
    )
    assert again.device == torch.device("cuda:0")
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.admit(
            BF16,
            "cuda:1",
            "auto",
            loaded_on=torch.device("cuda:0"),
            cuda_free=GIB,
            ram_free=16 * GIB,
            cuda_bf16=True,
        )


def test_precision_and_device_choices():
    assert (
        kandinsky_sr.admit(Q8, "mps", "fp16", total_ram=16 * GIB, mps_free=10 * GIB).compute_dtype
        == torch.float16
    )
    # Both variants were measured too slow on the CPU: refused there.
    for model in (Q8, BF16):
        with pytest.raises(kandinsky_sr.KandinskyRefused, match="too slow on the CPU"):
            kandinsky_sr.admit(model, "cpu", "auto", total_ram=64 * GIB)
    q8_cpu, bf16_cpu = replace(Q8, gpu_only=False), replace(BF16, gpu_only=False)
    cpu = kandinsky_sr.admit(q8_cpu, "cpu", "auto", total_ram=32 * GIB)
    assert (cpu.compute_dtype, cpu.vae_dtype) == (torch.float32, torch.float32)
    bf16_on_cpu = kandinsky_sr.admit(bf16_cpu, "cpu", "fp16", total_ram=32 * GIB)
    assert bf16_on_cpu.compute_dtype == torch.bfloat16
    for device in ("directml:0", "xpu:0", "openvino:GPU"):
        with pytest.raises(kandinsky_sr.KandinskyRefused, match="Apple, NVIDIA and AMD"):
            kandinsky_sr.admit(Q8, device, "auto", total_ram=32 * GIB)
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="on the CPU"):
        kandinsky_sr.admit(bf16_cpu, "cpu", "auto", total_ram=8 * GIB)


@pytest.mark.parametrize(
    ("params", "value"), [({}, 4), ({"creativity": 0}, 0), ({"creativity": 8}, 8)]
)
def test_creativity_comes_from_the_stage(params, value):
    assert kandinsky_sr.creativity_of(params) == value


@pytest.mark.parametrize("bad", [9, -1, True, "3", 2.5])
def test_a_bad_creativity_is_refused(bad):
    with pytest.raises(ValueError, match="0 to 8"):
        kandinsky_sr.creativity_of({"creativity": bad})


def fake_bundle(tmp_path: Path):
    """A catalog entry of the real shape with tiny files of known digests, installed."""
    files = []
    directory = tmp_path / "models" / "kandinsky_imagesr_2"
    directory.mkdir(parents=True)
    for role, name, content in (("transformer", "t.gguf", b"weights"), ("vae", "v.st", b"vae")):
        (directory / name).write_bytes(content)
        digest = hashlib.sha256(content).hexdigest()
        files.append(ModelFile(role, name, len(content), digest, "https://example.invalid/" + name))
    model = replace(Q8, files=tuple(files))
    return model, directory, ModelStore(tmp_path / "models")


def test_a_bundle_is_checked_against_its_place_and_digests(tmp_path):
    model, directory, store = fake_bundle(tmp_path)
    assert kandinsky_sr.verify_bundle(model, str(directory), store=store) == directory.resolve()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    with pytest.raises(ValueError, match="does not match the trusted catalog"):
        kandinsky_sr.verify_bundle(model, str(elsewhere), store=store)
    with pytest.raises(FileNotFoundError, match="not installed"):
        kandinsky_sr.verify_bundle(model, str(tmp_path / "missing"), store=store)
    (directory / "v.st").write_bytes(b"VAE")
    os.utime(directory / "v.st", (1, 1))
    with pytest.raises(ValueError, match="SHA-256"):
        kandinsky_sr.verify_bundle(model, str(directory), store=ModelStore(tmp_path / "models"))
    assert kandinsky_sr.bundle_files(model, directory) == (directory / "t.gguf", directory / "v.st")


def test_the_runtime_check_names_what_is_missing(monkeypatch):
    assert kandinsky_sr.runtime_issue() is None
    monkeypatch.setattr(
        kandinsky_sr, "_version", lambda name: (2, 2) if name == "torch" else (0, 42)
    )
    assert "PyTorch 2.5" in (kandinsky_sr.runtime_issue() or "")
    monkeypatch.setattr(
        kandinsky_sr, "_version", lambda name: (2, 9) if name == "torch" else (0, 36)
    )
    assert "Diffusers 0.38" in (kandinsky_sr.runtime_issue() or "")


def test_out_of_memory_advice_points_to_the_smaller_variant():
    assert "Choose Kandinsky ImageSR 2.0 Q8" in kandinsky_sr.out_of_memory_message(BF16, "cuda:0")
    assert "Choose" not in kandinsky_sr.out_of_memory_message(Q8, "mps")
    assert "1024-pixel tiles" in kandinsky_sr.out_of_memory_message(Q8, "cpu")


def test_the_catalog_pins_both_variants_and_their_shared_vae():
    # The 4B family; Flash (tests/test_kandinsky_flash.py) is its own family. Lane 400 added
    # the AMD-only INT8 ConvRot variant (tests/test_kandinsky_int8_convrot.py).
    kandinsky = [model for model in PHOTO_MODEL_CATALOG if model.family == "kandinsky_imagesr_2"]
    assert [model.model_id for model in kandinsky] == [
        "kandinsky_imagesr_2_q8",
        "kandinsky_imagesr_2_bf16",
        "kandinsky_imagesr_2_int8",
    ]
    for model in kandinsky:
        assert model.family == "kandinsky_imagesr_2" and model.scales == (1, 2, 4)
        assert model.license_name == "MIT AND Apache-2.0" and model.license_url.startswith(
            "https://"
        )
        assert {item.license_name for item in model.licenses} == {"MIT", "Apache-2.0"}
        for file in model.files:
            assert len(file.sha256) == 64 and file.download_url.startswith(
                "https://huggingface.co/"
            )
            assert "/resolve/main/" not in file.download_url
    assert Q8.files[1] == BF16.files[1] == kandinsky[2].files[1]
    assert Q8.files[0].size_bytes == 4_243_504_000 and BF16.files[0].size_bytes == 7_929_931_224


# ----- the photo job ---------------------------------------------------------------------------


def write_photo(path: Path, width: int = 70, height: int = 50) -> np.ndarray:
    pixels = np.random.default_rng(4).integers(0, 256, (height, width, 3), dtype=np.uint8)
    Image.fromarray(pixels).save(path)
    return pixels


def job_data(tmp_path: Path, source: Path, *, scale=2, params=None, model_id=Q8.model_id):
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    bundle = str(tmp_path / "bundle")
    stage = {"kind": "upscale", "role": "primary", "model_id": model_id, "model_path": bundle}
    if params is not None:
        stage["params"] = params
    return {
        "job_id": "k1",
        "image_path": str(source),
        "model_path": bundle,
        "output_path": str(tmp_path / "out.png"),
        "scratch_directory": str(scratch),
        "output_temporary_directory": str(scratch),
        "output_format": "png",
        "device": "cpu",
        "tile_size": 64,
        "halo": 8,
        "precision": "auto",
        "jpeg_quality": 95,
        "preserve_metadata": False,
        "safe_memory": True,
        "preview_enabled": False,
        "output_scale": scale,
        "stages": [stage],
    }


def make_runner(monkeypatch, tmp_path, pipeline, *, keep_partial=None, cancel=None):
    seen = {}
    monkeypatch.setattr(kandinsky_sr, "verify_bundle", lambda model, supplied, **_: Path(supplied))
    monkeypatch.setattr(
        kandinsky_sr,
        "admit",
        lambda model, device, precision, **_: kandinsky_sr.Admission(
            torch.device("cpu"), torch.float32, torch.float32, "kandinsky-cpu"
        ),
    )

    def load(engine, model, directory, admission, **_):
        seen["model"] = model.model_id
        engine.keep_loaded(
            str(directory), pipeline, admission.device, torch.float32, "kandinsky-cpu"
        )
        return pipeline

    monkeypatch.setattr(kandinsky_sr, "load", load)
    adapter = SimpleNamespace(
        inspect=lambda _path: pytest.fail("a bundle is not inspected as a checkpoint"),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
    )
    emitted = []
    runner = ImageJobRunner(
        engine=InferenceEngine(adapter),
        model_adapter=adapter,
        cancel_event=cancel or threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _packet: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False, flush=lambda: None
        ),
        keep_partial=keep_partial,
    )
    return runner, emitted, seen


def test_a_photo_job_upscales_with_kandinsky_into_its_output(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    pipeline = StubPipeline()
    runner, emitted, seen = make_runner(monkeypatch, tmp_path, pipeline)
    data = job_data(tmp_path, source, scale=2, params={"creativity": 6})
    validate_image_job(data)
    runner.run("k1", data)
    completed = [m for m in emitted if isinstance(m, JobCompleted)]
    assert completed and not completed[0].partial
    with Image.open(data["output_path"]) as result:
        assert result.size == (140, 100)
    assert seen["model"] == Q8.model_id
    total = E.plan_tiles(50, 70, 2, tile_size=64).count
    tiles = [m for m in emitted if isinstance(m, TileUpdate) and m.phase == "completed"]
    assert len(tiles) == total == pipeline.calls
    assert [m.completed_tiles for m in tiles] == list(range(1, total + 1))
    # Each finished tile reports its count and the time left, as the upscalers do.
    updates = [m for m in emitted if isinstance(m, ProgressUpdate)]
    assert [(m.completed_tiles, m.total_tiles) for m in updates][-total:] == [
        (index, total) for index in range(1, total + 1)
    ]
    assert all(m.estimated_remaining_seconds >= 0 for m in updates)
    assert runner.engine.loaded_entry(data["model_path"])[0] is pipeline


@pytest.mark.parametrize(("uses_mlx", "tile_count"), [(False, 9), (True, 4)])
def test_photo_job_reports_the_tiles_used_by_its_kandinsky_backend(
    tmp_path, monkeypatch, uses_mlx, tile_count
):
    source = tmp_path / "in.png"
    write_photo(source, width=60, height=60)
    pipeline = tiny_pipeline()
    pipeline.uses_mlx = uses_mlx
    runner, emitted, _ = make_runner(monkeypatch, tmp_path, pipeline)
    data = job_data(tmp_path, source, scale=2)

    runner.run("k1", data)

    completed = [message for message in emitted if isinstance(message, JobCompleted)]
    assert len(completed) == 1 and not completed[0].partial
    tiles = [
        message
        for message in emitted
        if isinstance(message, TileUpdate) and message.phase == "completed"
    ]
    assert [message.completed_tiles for message in tiles] == list(range(1, tile_count + 1))
    updates = [message for message in emitted if isinstance(message, ProgressUpdate)][-tile_count:]
    assert [message.total_tiles for message in updates] == [tile_count] * tile_count
    assert all(message.percentage < 100 for message in updates[:-1])
    assert updates[-1].percentage == 100
    with Image.open(data["output_path"]) as result:
        assert result.size == (120, 120)


def test_upscale_at_one_times_runs_the_x1_mode(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    pipeline = StubPipeline()
    runner, emitted, _ = make_runner(monkeypatch, tmp_path, pipeline)
    data = job_data(tmp_path, source, scale=1)
    runner.run("k1", data)
    assert pipeline.calls == E.plan_tiles(50, 70, 1, tile_size=64).count > 0
    with Image.open(data["output_path"]) as result:
        assert result.size == (70, 50)


def test_three_times_runs_x4_and_saves_three_times(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    runner, _, _ = make_runner(monkeypatch, tmp_path, StubPipeline())
    data = job_data(tmp_path, source, scale=3)
    runner.run("k1", data)
    with Image.open(data["output_path"]) as result:
        assert result.size == (210, 150)


@pytest.mark.parametrize(
    ("box", "size", "factor"),
    [
        # 70 x 50 asked for 100 px wide: x1.43, so the x2 mode, resized down to the pixels.
        ({"max_width": 100}, (100, 71), 2),
        # Asked for 200 px wide: x2.86, so the x4 mode, resized down.
        ({"max_width": 200}, (200, 143), 4),
        # Asked for 140 px wide: exactly x2.
        ({"max_width": 140}, (140, 100), 2),
        # Beyond x4 the model's x4 picture is enlarged by resampling.
        ({"max_width": 350}, (350, 250), 4),
    ],
)
def test_a_target_size_runs_the_smallest_mode_that_reaches_it(
    tmp_path, monkeypatch, box, size, factor
):
    source = tmp_path / "in.png"
    write_photo(source)
    pipeline = StubPipeline()
    runner, emitted, _ = make_runner(monkeypatch, tmp_path, pipeline)
    data = job_data(tmp_path, source, scale=None)
    data["target_size"] = box
    validate_image_job(data)
    runner.run("k1", data)
    assert [m for m in emitted if isinstance(m, JobCompleted)]
    assert pipeline.calls == E.plan_tiles(50, 70, factor, tile_size=64).count
    with Image.open(data["output_path"]) as result:
        assert result.size == size


def test_a_target_size_under_the_photo_runs_no_kandinsky_not_even_at_x1(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    pipeline = StubPipeline()
    runner, emitted, seen = make_runner(monkeypatch, tmp_path, pipeline)
    data = job_data(tmp_path, source, scale=None)
    data["target_size"] = {"max_width": 35}
    runner.run("k1", data)
    assert [m for m in emitted if isinstance(m, JobCompleted)]
    assert pipeline.calls == 0 and "model" not in seen
    with Image.open(data["output_path"]) as result:
        assert result.size == (35, 25)


def test_a_stop_that_keeps_the_part_saves_the_finished_rows(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    cancel = threading.Event()

    class StopsLater(StubPipeline):
        def infer_tile(self, pixels, timestep, index):
            if self.calls == 7:
                cancel.set()
            return super().infer_tile(pixels, timestep, index)

    runner, emitted, _ = make_runner(
        monkeypatch, tmp_path, StopsLater(), keep_partial=lambda: True, cancel=cancel
    )
    data = job_data(tmp_path, source, scale=4)
    runner.run("k1", data)
    completed = [m for m in emitted if isinstance(m, JobCompleted)]
    assert completed and completed[0].partial
    assert completed[0].output_path.endswith("_partial.png")
    with Image.open(completed[0].output_path) as result:
        assert result.size == (280, 200)


def test_running_out_of_memory_says_the_tile_cannot_shrink(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    oom = RuntimeError("MPS backend out of memory (MPS allocated: 9 GB)")
    runner, _, _ = make_runner(monkeypatch, tmp_path, StubPipeline(fail_at=1, error=oom))
    data = job_data(tmp_path, source)
    with pytest.raises(PipelineStageError, match="fixed 1024-pixel tiles") as failed:
        runner.run("k1", data)
    assert "out of memory" not in str(failed.value)
    assert runner.engine.loaded_entry(data["model_path"]) is None


def test_a_creativity_above_eight_is_refused_before_the_model_loads(tmp_path, monkeypatch):
    source = tmp_path / "in.png"
    write_photo(source)
    runner, _, _ = make_runner(monkeypatch, tmp_path, StubPipeline())
    data = job_data(tmp_path, source, params={"creativity": 9})
    with pytest.raises(ValueError, match="<= 8"):
        runner.run("k1", data)


def test_creativity_on_another_upscaler_is_refused(tmp_path):
    source = tmp_path / "in.png"
    write_photo(source)
    info = NormalizedModelInfo("Identity", 2, 3, 3, True, False, 1, 1, "id.pth", [])
    adapter = SimpleNamespace(
        inspect=lambda _path: info, release=lambda: None, status_callback=None, cancel_event=None
    )
    runner = ImageJobRunner(
        engine=InferenceEngine(adapter),
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=lambda _message: None,
        emit_preview=lambda _packet: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False
        ),
    )
    data = job_data(tmp_path, source, params={"creativity": 3}, model_id="span_photo_x4")
    with pytest.raises(PipelineStageError, match="Kandinsky ImageSR only"):
        runner.run("k1", data)


def test_only_kandinsky_keeps_its_stage_at_one_times():
    kandinsky = [{"kind": "upscale", "role": "primary", "model_id": Q8.model_id, "model_path": "b"}]
    pipeline = resolve_image_pipeline(raw_stages=kandinsky, model_path="b", output_scale=1)
    assert pipeline.primary is not None and pipeline.primary.model_id == Q8.model_id
    other = [{"kind": "upscale", "role": "primary", "model_id": "span_photo_x4", "model_path": "m"}]
    assert resolve_image_pipeline(raw_stages=other, model_path="m", output_scale=1).primary is None


def test_the_engine_lists_its_feature():
    from localsr.worker.server import _engine_features

    features = _engine_features(["spandrel_image"])
    assert kandinsky_sr.FEATURE in features
    # Flash (Labs) runs wherever the 4B runs; the host gates it behind its Labs switch.
    assert kandinsky_sr.FLASH_FEATURE in features


def test_batches_leave_kandinsky_photos_to_the_normal_runner(tmp_path):
    from localsr.worker.image_batch import batch_settings

    data = job_data(tmp_path, tmp_path / "in.png")
    data.update(device="mps", neural_engine=True)
    assert batch_settings(data) is None


def test_the_preview_patch_runs_kandinsky_on_the_region(tmp_path, monkeypatch):
    from localsr.protocol.messages import PatchStage
    from localsr.worker.patch_preview import PatchCache, PatchRunner

    source = tmp_path / "in.png"
    write_photo(source, 120, 90)
    pipeline = StubPipeline()
    runner, _, _ = make_runner(monkeypatch, tmp_path, pipeline)
    emitted = []
    patch = PatchRunner(
        engine=runner.engine,
        model_adapter=runner.model_adapter,
        cancel_event=threading.Event(),
        emit=emitted.append,
        cache=PatchCache(),
    )
    stage = {
        "kind": "upscale", "role": "primary", "model_id": Q8.model_id,
        "model_path": str(tmp_path / "bundle"), "params": {"creativity": 2},
    }  # fmt: skip
    request = {
        "patch_id": "p1", "slot": "a", "image_path": str(source),
        "region": {"x": 10, "y": 10, "width": 40, "height": 30}, "stages": [stage],
        "device": "cpu", "precision": "auto", "tile_size": 64, "halo": 8, "safe_memory": True,
        "output_scale": 2,
    }  # fmt: skip
    patch.run("p1", request)
    done = [m for m in emitted if isinstance(m, PatchStage) and m.state == "done"]
    assert done and (done[0].width, done[0].height) == (80, 60)
    assert not done[0].cached
    calls = pipeline.calls
    assert calls > 0
    # The same square again runs no tile and says so, so its time is not the model's.
    emitted.clear()
    patch.run("p2", request)
    again = [m for m in emitted if isinstance(m, PatchStage) and m.state == "done"]
    assert again[0].cached and pipeline.calls == calls
    # Another creativity is another picture: the model runs again.
    emitted.clear()
    stage["params"] = {"creativity": 7}
    patch.run("p3", request)
    other = [m for m in emitted if isinstance(m, PatchStage) and m.state == "done"]
    assert not other[0].cached and pipeline.calls > calls


# ----- the real bundle (optional) --------------------------------------------------------------

REAL_BUNDLE = os.environ.get("LOCALSR_KANDINSKY_BUNDLE", "")


@pytest.mark.skipif(
    not REAL_BUNDLE, reason="set LOCALSR_KANDINSKY_BUNDLE to a downloaded Kandinsky bundle"
)
def test_the_real_q8_bundle_enhances_a_crop_faithfully():
    """x1 at creativity 0 on a smooth gradient with an edge: the result stays close to it."""
    directory = Path(REAL_BUNDLE)
    device = "mps" if torch.backends.mps.is_available() else "cpu"
    admission = kandinsky_sr.admit(Q8, device, "auto")
    transformer, vae = kandinsky_sr.bundle_files(Q8, directory)
    pipeline = E.load_bundle(
        transformer,
        vae,
        quantized=True,
        device=admission.device,
        compute_dtype=admission.compute_dtype,
        vae_dtype=admission.vae_dtype,
    )
    ramp = torch.linspace(0.1, 0.9, 256)
    image = torch.stack([ramp[None, :].expand(256, 256), ramp[:, None].expand(256, 256),
                         torch.full((256, 256), 0.5)])  # fmt: skip
    image[:, 100:156, 100:156] = 0.95
    _, rows = run_collect(pipeline, image, 1, 0)
    out = torch.cat([pixels for _, pixels in rows], dim=1)
    assert out.shape == image.shape and torch.isfinite(out).all()
    psnr = -10 * torch.log10(F.mse_loss(out, image))
    assert psnr > 28


def test_a_video_job_refuses_kandinsky(capsys):
    from localsr.worker.server import WorkerServer

    server = WorkerServer.__new__(WorkerServer)
    server._lazy_lock = threading.Lock()
    server.cancel_event = threading.Event()
    server._engine = SimpleNamespace(take_notes=lambda: [], status_callback=None)
    server._model_adapter = SimpleNamespace(status_callback=None, cancel_event=None)
    stage = {"kind": "upscale", "role": "primary", "model_id": Q8.model_id, "model_path": "/b"}
    data = {"model_kind": "spandrel_image", "model_path": "/b", "output_scale": 2,
            "device": "mps", "stages": [stage]}  # fmt: skip
    with pytest.raises(ValueError, match="runs on photos only"):
        server._run_video_job("v1", data)


def test_a_stop_in_the_third_tile_row_keeps_two_rows_of_tiles_and_says_so(tmp_path, monkeypatch):
    """The host prints "kept {len(finished_tiles)} of {total_tiles} tiles": fourteen tiles ran,
    the first two rows of six are final, so twelve of 24 were kept, not "1 of 24"."""
    source = tmp_path / "in.png"
    write_photo(source)
    cancel = threading.Event()

    class StopsLater(StubPipeline):
        def infer_tile(self, pixels, timestep, index):
            if self.calls == 14:  # the stop is seen before the next tile: 14 ran
                cancel.set()
            return super().infer_tile(pixels, timestep, index)

    runner, emitted, _ = make_runner(
        monkeypatch, tmp_path, StopsLater(), keep_partial=lambda: True, cancel=cancel
    )
    runner.run("k1", job_data(tmp_path, source, scale=4))
    completed = [m for m in emitted if isinstance(m, JobCompleted)][0]
    # Tile rows of six: the third row's start made the first two rows final.
    assert completed.partial and completed.total_tiles == 24
    assert len(completed.finished_tiles) == 12
    covered = sum(w * h for _x, _y, w, h in completed.finished_tiles)
    assert covered == 280 * 96 and all(box[1] < 96 for box in completed.finished_tiles)


def test_the_bar_follows_kandinsky_tiles_not_their_overlapping_boxes(tmp_path, monkeypatch):
    """Each tile box overlaps its neighbours by a quarter, so adding their areas against the
    output's brought the bar to 100 % at about half the tiles (29 / 58 / 88 / 100 ...)."""
    from localsr.worker import job_progress

    source = tmp_path / "in.png"
    write_photo(source, width=70, height=50)
    clock = [1000.0]
    real_init = job_progress.ImageJobProgress.__init__

    def init(self, *args, **kwargs):
        real_init(self, *args, clock=lambda: clock[0], **kwargs)

    monkeypatch.setattr(job_progress.ImageJobProgress, "__init__", init)

    class Timed(StubPipeline):
        def infer_tile(self, pixels, timestep, index):
            clock[0] += 30.0
            return super().infer_tile(pixels, timestep, index)

    runner, emitted, _ = make_runner(monkeypatch, tmp_path, Timed())
    runner.run("k1", job_data(tmp_path, source, scale=2))
    total = E.plan_tiles(50, 70, 2, tile_size=64).count
    bars = [m.percentage for m in emitted if isinstance(m, ProgressUpdate)][-total:]
    assert len(bars) == total and total >= 4
    assert bars == sorted(bars)
    # Only the last tile reaches 100 %, and the bar is about where the tile count is.
    assert all(bar < 99.0 for bar in bars[:-1]) and bars[-1] == 100.0
    for done, bar in enumerate(bars, start=1):
        assert abs(bar - 100.0 * done / total) < 12.0


def test_tile_work_scale_makes_the_overlapping_boxes_add_up_to_the_picture():
    for height, width, factor in ((50, 70, 2), (50, 70, 4), (40, 40, 1), (300, 500, 2)):
        plan = E.plan_tiles(height, width, factor, tile_size=64)
        out_w, out_h = plan.output_width, plan.output_height
        boxes = [
            (min(left * factor + 64, out_w) - min(left * factor, out_w))
            * (min(top * factor + 64, out_h) - min(top * factor, out_h))
            for top in plan.tops
            for left in plan.lefts
        ]
        scale = kandinsky_sr.tile_work_scale(height, width, factor, 64)
        assert sum(boxes) * scale == pytest.approx(out_w * out_h)
        if plan.count > 1:
            assert scale < 1.0


def test_a_gpu_admission_reads_the_free_memory_after_emptying_the_cache(monkeypatch):
    """A released model's blocks stay in PyTorch's cache, which the driver counts as used: the
    second Kandinsky job on a 16 GB card saw about 7 GiB free of the 11.5 GiB it needs."""
    from contextlib import contextmanager

    held = {"cached": 9 * GIB}  # a card of 16 GiB with nothing else on it
    calls: list = []

    @contextmanager
    def on_device(index):
        calls.append(("device", index))
        yield

    def empty_cache():
        calls.append("empty_cache")
        held["cached"] = 0

    monkeypatch.setattr(torch.cuda, "device", on_device)
    monkeypatch.setattr(torch.cuda, "empty_cache", empty_cache)
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: True)
    monkeypatch.setattr(
        torch.cuda, "mem_get_info", lambda _device: (16 * GIB - held["cached"], 16 * GIB)
    )
    admitted = kandinsky_sr.admit(BF16, "cuda:1", "auto")
    assert admitted.device == torch.device("cuda:1")
    assert calls == [("device", 1), "empty_cache", ("device", torch.device("cuda:1"))]
    # A reading the caller supplies is used as it is.
    calls.clear()
    kandinsky_sr.admit(Q8, "cuda:0", "auto", cuda_free=10 * GIB, cuda_bf16=True)
    assert calls == []


def test_a_refusal_reaches_the_status_line_without_the_stage_prefix(tmp_path, monkeypatch):
    """ "upscale stage (kandinsky_imagesr_2_q8) failed: ..." in front of a sentence that
    already says what to change only hid it."""
    from localsr.core.disk_space import failure_fields

    source = tmp_path / "in.png"
    write_photo(source)
    runner, _, _ = make_runner(monkeypatch, tmp_path, StubPipeline())
    sentence = (
        "Kandinsky ImageSR 2.0 Q8 needs a Mac with at least 16 GB of memory; this one has 8 GB."
    )

    def refuse(model, device, precision, **_):
        raise kandinsky_sr.KandinskyRefused(sentence)

    monkeypatch.setattr(kandinsky_sr, "admit", refuse)
    data = job_data(tmp_path, source)
    with pytest.raises(PipelineStageError) as failed:
        runner.run("k1", data)
    assert str(failed.value) == sentence
    assert failure_fields(failed.value, data["output_path"])["error_message"] == sentence
    assert failed.value.stage.model_id == Q8.model_id  # the job's log still knows the stage


def test_kandinsky_load_lifts_a_prior_spandrel_memory_limit(tmp_path, monkeypatch):
    """A Spandrel fix or earlier job caps PyTorch's MPS allocator at 0.52 (6.16 GiB on a 16 GB
    Mac); Kandinsky must clear that cap before loading or reusing its bundle, and clear the
    engine's cached cap record so the next Spandrel fix restores it."""
    from localsr.image_models.kandinsky_sr import engine as k_engine

    fractions: list[tuple[str, float]] = []
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    # The backend is only pretended: real Metal calls crash where Metal is not usable (CI).
    monkeypatch.setattr(torch.mps, "empty_cache", lambda: None, raising=False)
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", lambda: int(11.84 * GIB), raising=False
    )
    import psutil

    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 0, raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=12 * GIB)
    )
    monkeypatch.setattr(
        torch.mps, "set_per_process_memory_fraction", lambda f: fractions.append(("mps", f))
    )
    monkeypatch.setattr(
        torch.cuda,
        "set_per_process_memory_fraction",
        lambda f, _d=None: fractions.append(("cuda", f)),
    )
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d=None: (10 * GIB, 12 * GIB))

    info = NormalizedModelInfo("RealPLKSR", 1, 3, 3, True, False, 1, 1, "denoise.pth", [])
    adapter = SimpleNamespace(
        load=lambda _p, _d, _pr, **_k: (torch.nn.Identity(), None),
        release=lambda: None,
        status_callback=None,
        cancel_event=None,
    )
    engine = InferenceEngine(adapter)
    engine.neural_engine_enabled = False
    monkeypatch.setattr(engine, "_attach_status", lambda _m: None)

    fix_path = str(tmp_path / "denoise.pth")
    engine.load_model(fix_path, "mps", "auto", info, safe_memory=True)
    assert fractions == [("mps", 0.52)]
    engine.release_model(fix_path)

    stub = StubPipeline()
    monkeypatch.setattr(k_engine, "load_bundle", lambda *_a, **_k: stub)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    admission = kandinsky_sr.Admission(
        torch.device("mps"), torch.bfloat16, torch.bfloat16, "kandinsky-mps"
    )
    kandinsky_sr.load(engine, Q8, bundle_dir, admission)
    assert fractions[-1] == ("mps", 0.0)

    # Next fix step re-applies the Spandrel limit, and a cache hit lifts it again.
    engine.load_model(fix_path, "mps", "auto", info, safe_memory=True)
    assert fractions[-1] == ("mps", 0.52)
    engine.release_model(fix_path)
    kandinsky_sr.load(engine, Q8, bundle_dir, admission)
    assert fractions[-1] == ("mps", 0.0)

    # CUDA limits are lifted back to 1.0 as well.
    engine.load_model(fix_path, "cuda:0", "auto", info, safe_memory=True)
    assert fractions[-1][0] == "cuda" and fractions[-1][1] < 1.0
    engine.release_model(fix_path)
    cuda_admission = kandinsky_sr.Admission(
        torch.device("cuda:0"), torch.bfloat16, torch.bfloat16, "kandinsky-cuda"
    )
    monkeypatch.setattr(torch.cuda, "is_bf16_supported", lambda: True)
    kandinsky_sr.load(engine, Q8, bundle_dir, cuda_admission)
    assert fractions[-1] == ("cuda", 1.0)


def _run_noise_kandinsky_pair(
    tmp_path, monkeypatch, *, obtainable_ram: int
) -> tuple[int, list[str]]:
    """Run two Noise + Kandinsky jobs on mocked MPS and return (load_bundle calls, event log)."""
    import psutil

    from localsr.core import edit_memory
    from localsr.core.output_writer import OutputWriter
    from localsr.image_models.kandinsky_sr import engine as k_engine

    source = tmp_path / "in.png"
    write_photo(source)
    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    fix_path = tmp_path / "1xDeNoise_realplksr_otf.pth"
    fix_path.write_bytes(b"fix")

    events: list[str] = []
    monkeypatch.setenv("LOCALSR_KANDINSKY_MLX", "0")
    monkeypatch.setattr(kandinsky_sr, "verify_bundle", lambda model, supplied, **_: Path(supplied))
    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: True)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: True)
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", lambda: int(11.84 * GIB), raising=False
    )
    monkeypatch.setattr(torch.mps, "driver_allocated_memory", lambda: 0, raising=False)
    monkeypatch.setattr(torch.mps, "current_allocated_memory", lambda: 0, raising=False)
    monkeypatch.setattr(
        torch.mps, "set_per_process_memory_fraction", lambda _f: None, raising=False
    )
    monkeypatch.setattr(
        torch.mps, "empty_cache", lambda: events.append("empty_cache"), raising=False
    )
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=6 * GIB)
    )
    monkeypatch.setattr(
        edit_memory,
        "read_host_memory",
        lambda unified=False: edit_memory.EditMemory(
            total_ram=16 * GIB,
            available_ram=min(obtainable_ram, 6 * GIB),
            obtainable_ram=obtainable_ram,
            unified=unified,
            pressure="low",
        ),
    )

    pipeline = StubPipeline()
    pipeline.vae_dtype = torch.bfloat16
    load_calls = 0

    def fake_load_bundle(*_args, **kwargs):
        nonlocal load_calls
        load_calls += 1
        events.append(f"load_bundle:{load_calls}")
        pipeline.low_memory = kwargs.get("plan")
        return pipeline

    monkeypatch.setattr(k_engine, "load_bundle", fake_load_bundle)
    fix_info = NormalizedModelInfo("RealPLKSR", 1, 3, 3, True, False, 1, 1, str(fix_path), [])
    adapter: Any = SimpleNamespace(
        inspect=lambda _p: fix_info, release=lambda: None, status_callback=None, cancel_event=None
    )
    engine = InferenceEngine(adapter)

    def fake_process_image(**kwargs):
        events.append("fix")
        arr = kwargs["img_data"]["tensor"].clamp(0, 1).mul(255).round().byte().numpy()
        writer = OutputWriter(
            arr.shape, dtype=np.uint8, temporary_directory=kwargs["temporary_directory"]
        )
        assert writer.mmap is not None
        writer.mmap[:] = arr
        writer.mmap.flush()
        return writer

    monkeypatch.setattr(engine, "process_image", fake_process_image)

    def make_preview(*_a, **_k) -> Any:
        return SimpleNamespace(close=lambda: None, submit=lambda **_: False, flush=lambda: None)

    runner = ImageJobRunner(
        engine=engine,
        model_adapter=adapter,
        cancel_event=threading.Event(),
        emit=lambda _m: None,
        emit_preview=lambda _p: None,
        preview_factory=make_preview,
    )
    for idx in (1, 2):
        data = job_data(tmp_path, source, scale=2)
        data["job_id"] = f"k{idx}"
        data["device"] = "mps"
        data["model_path"] = str(bundle_dir)
        data["output_path"] = str(tmp_path / f"out-{idx}.png")
        data["stages"] = [
            {
                "kind": "restore",
                "role": "fix",
                "fix": "noise",
                "model_id": "denoise_realplksr_1x",
                "model_path": str(fix_path),
            },
            {
                "kind": "upscale",
                "role": "primary",
                "model_id": Q8.model_id,
                "model_path": str(bundle_dir),
                "params": {"creativity": 4},
            },
        ]
        runner.run(f"k{idx}", data)
    return load_calls, events


def test_a_batch_with_a_fix_keeps_kandinsky_resident_when_memory_allows(tmp_path, monkeypatch):
    """In a multi-photo Noise + Kandinsky job sequence, Kandinsky stays resident across the
    second photo's fix step when free memory after empty_cache() allows it."""
    load_calls, events = _run_noise_kandinsky_pair(tmp_path, monkeypatch, obtainable_ram=10 * GIB)
    assert load_calls == 1
    assert "empty_cache" in events
    assert events.index("empty_cache") < events.index("fix", events.index("fix") + 1)


def test_can_keep_resident_checks_empty_cache_free_memory_peak_and_mps_cap(monkeypatch):
    """Admission empties the allocator cache first, then checks free memory against the
    bundle's peak headroom above its weights (plus the fix's peak and Metal cap)."""
    from localsr.core import edit_memory

    cache_calls: list[str] = []
    mps = torch.device("mps")
    cuda0 = torch.device("cuda:0")
    q8_headroom = Q8.peak_memory_bytes - kandinsky_sr.bundle_weights_bytes(Q8)

    # MPS: enough free memory and inside the 6.16 GiB Spandrel cap -> keep.
    assert kandinsky_sr.can_keep_resident(
        Q8,
        "mps",
        "auto",
        loaded_device=mps,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        preprocess_peak_bytes=1000 * 1024**2,
        free_memory=q8_headroom,
        mps_cap_bytes=int(6.16 * GIB),
        empty_cache=cache_calls.append,
    )
    assert cache_calls == ["mps"]

    # MPS: free memory below bundle headroom -> evict.
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "mps",
        "auto",
        loaded_device=mps,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        preprocess_peak_bytes=1000 * 1024**2,
        free_memory=q8_headroom - 1,
        mps_cap_bytes=int(6.16 * GIB),
        empty_cache=cache_calls.append,
    )

    # MPS: heavy fix (4 GB NAFNet) + 4.11 GiB Q8 exceeds 6.16 GiB Spandrel cap -> evict.
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "mps",
        "auto",
        loaded_device=mps,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        preprocess_peak_bytes=4000 * 1024**2,
        free_memory=9 * GIB,
        mps_cap_bytes=int(6.16 * GIB),
        empty_cache=cache_calls.append,
    )

    # MPS: critical kernel memory pressure -> evict even if obtainable looks large.
    monkeypatch.setattr(
        edit_memory,
        "read_host_memory",
        lambda unified=False: edit_memory.EditMemory(
            total_ram=16 * GIB,
            available_ram=2 * GIB,
            obtainable_ram=9 * GIB,
            unified=unified,
            pressure="critical",
        ),
    )
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "mps",
        "auto",
        loaded_device=mps,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        preprocess_peak_bytes=1000 * 1024**2,
        mps_cap_bytes=int(6.16 * GIB),
        empty_cache=cache_calls.append,
    )

    # CUDA: checks empty_cache before reading free VRAM against (peak_vram - weights) / fix.
    cuda_headroom = Q8.peak_vram_bytes - kandinsky_sr.bundle_weights_bytes(Q8)
    assert kandinsky_sr.can_keep_resident(
        Q8,
        "cuda:0",
        "auto",
        loaded_device=cuda0,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        preprocess_peak_bytes=1000 * 1024**2,
        free_memory=cuda_headroom,
        cuda_bf16=True,
        empty_cache=cache_calls.append,
    )
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "cuda:0",
        "auto",
        loaded_device=cuda0,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        preprocess_peak_bytes=1000 * 1024**2,
        free_memory=cuda_headroom - 1,
        cuda_bf16=True,
        empty_cache=cache_calls.append,
    )
    # Device or dtype mismatch -> evict without reading memory.
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "cuda:1",
        "auto",
        loaded_device=cuda0,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        free_memory=16 * GIB,
        cuda_bf16=True,
        empty_cache=cache_calls.append,
    )
    assert not kandinsky_sr.can_keep_resident(
        Q8,
        "mps",
        "fp16",
        loaded_device=mps,
        loaded_compute_dtype=torch.bfloat16,
        loaded_vae_dtype=torch.bfloat16,
        free_memory=16 * GIB,
        empty_cache=cache_calls.append,
    )


def test_a_batch_with_a_fix_evicts_kandinsky_when_free_memory_is_low(tmp_path, monkeypatch):
    """When obtainable memory on a 16 GB Mac is below the bundle's peak headroom, Kandinsky
    is released before the second photo's fix step and reloaded afterwards."""
    load_calls, _ = _run_noise_kandinsky_pair(tmp_path, monkeypatch, obtainable_ram=5 * GIB)
    assert load_calls == 2


def test_heavy_non_fix_preprocess_step_does_not_keep_kandinsky_resident(tmp_path):
    """Steps like Remove background hold several GiB on their own and must run alone."""
    from localsr.core.pipeline import resolve_image_pipeline
    from localsr.worker.image_job import _resident_kandinsky_key

    bundle_dir = tmp_path / "bundle"
    bundle_dir.mkdir()
    bg_path = tmp_path / "birefnet.safetensors"
    bg_path.write_bytes(b"bg")
    pipeline = resolve_image_pipeline(
        raw_stages=[
            {
                "kind": "remove_background",
                "model_id": "birefnet_general",
                "model_path": str(bg_path),
            },
            {
                "kind": "upscale",
                "role": "primary",
                "model_id": Q8.model_id,
                "model_path": str(bundle_dir),
            },
        ],
        model_path=str(bundle_dir),
        output_scale=2,
    )
    engine = InferenceEngine(None)
    stub = StubPipeline()
    stub.vae_dtype = torch.bfloat16
    engine.keep_loaded(str(bundle_dir), stub, torch.device("mps"), torch.bfloat16, "kandinsky-mps")
    assert _resident_kandinsky_key(engine, pipeline, {"device": "mps", "precision": "auto"}) is None


@pytest.mark.parametrize(
    ("is_built", "is_available"),
    [(True, False), (False, True), (False, False)],
)
def test_mps_memory_queries_fall_back_without_touching_metal_when_mps_is_unusable(
    monkeypatch, is_built, is_available
):
    """On a Mac without a usable Metal device (like CI's macOS VMs), torch.mps memory queries
    segfault instead of raising. Guard every one behind is_built() and is_available()."""
    import psutil

    from localsr.core import benchmark_v2, hardware, inference, lowlight, video_memory
    from localsr.video_models.seedvr2.vendor.optimization import memory_manager as seedvr2_mem
    from localsr.worker import image_job

    calls: list[str] = []

    def segfault_proxy(name: str):
        def _boom():
            calls.append(name)
            raise SystemError(f"torch.mps.{name} called while MPS is unusable")

        return _boom

    monkeypatch.setattr(torch.backends.mps, "is_built", lambda: is_built)
    monkeypatch.setattr(torch.backends.mps, "is_available", lambda: is_available)
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", segfault_proxy("recommended_max_memory"), raising=False
    )
    monkeypatch.setattr(
        torch.mps,
        "driver_allocated_memory",
        segfault_proxy("driver_allocated_memory"),
        raising=False,
    )
    monkeypatch.setattr(
        torch.mps,
        "current_allocated_memory",
        segfault_proxy("current_allocated_memory"),
        raising=False,
    )
    monkeypatch.setattr(torch.mps, "empty_cache", segfault_proxy("empty_cache"), raising=False)
    monkeypatch.setattr(
        psutil, "virtual_memory", lambda: SimpleNamespace(total=16 * GIB, available=6 * GIB)
    )
    monkeypatch.setattr(hardware, "_system_memory", lambda: (16 * GIB, 6 * GIB))
    monkeypatch.setattr(
        hardware,
        "_system_pressure_snapshot",
        lambda _total, _available: {
            "system_memory_pressure_percent": 50.0,
            "system_memory_pressure_level": "low",
            "system_compressed_memory": 0,
            "system_swap_total": 0,
            "system_swap_used": 0,
        },
    )

    free, reason = kandinsky_sr.memory_reading("mps")
    assert free == 6 * GIB and "RAM" in reason

    assert kandinsky_sr.can_keep_resident(
        Q8,
        "mps",
        "auto",
        loaded_device=torch.device("mps"),
        preprocess_peak_bytes=GIB,
        free_memory=16 * GIB,
        empty_cache=lambda _d: None,
    )

    assert hardware._mps_memory(16 * GIB, 6 * GIB) == (int(16 * GIB * 0.75), int(6 * GIB * 0.85))
    snapshot = hardware.get_memory_snapshot("mps")
    assert snapshot["device_total_memory"] == 16 * GIB
    assert snapshot["device_free_memory"] == 6 * GIB
    assert snapshot["mps_recommended_max_memory"] == 0
    assert snapshot["mps_driver_allocated_memory"] == 0
    assert snapshot["mps_tensor_allocated_memory"] == 0

    mps = torch.device("mps")
    assert lowlight.analysis_budget(mps, safe_memory=True) == int(
        16 * GIB * lowlight.CPU_MEMORY_SHARE
    )
    assert inference._device_memory_in_use(mps) is None
    assert inference._device_memory_cap(mps, 0.52) is None
    assert benchmark_v2._PeakMemorySampler(mps)._sample_device() is None
    assert video_memory.read_memory("mps")["gpu_sample_available"] is False
    assert image_job._cached_device_bytes(mps) == 0
    assert seedvr2_mem.get_vram_usage() == (0.0, 0.0, 0.0, 0.0)
    assert calls == []
