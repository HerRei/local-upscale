"""Kandinsky ImageSR 2.0 Flash (Labs) and the optional TAEF1 autoencoder.

Flash is a 2B, 47-block finetune of the 4B transformer: every block has its own attention
and feed-forward width (``flash_layout``), attention is a sliding 31 x 31 token neighbourhood,
and the whole photo shares one latent grid. The references below are transcriptions of
kandinsky-image-sr 1.2.0 (``fast.py``: ``neighborhood``, ``predict``, ``vae_grid``,
``wavelet``; ``pipeline.py``: ``use_taef1``) written as plainly as possible; the engine's
versions must give the same numbers. Every test runs on the CPU with tiny dimensions except the
MLX ones, which need Apple Silicon.
"""

from __future__ import annotations

import importlib
import math
import platform
import sys
from types import SimpleNamespace

import numpy as np
import pytest
import torch
import torch.nn.functional as F
from test_kandinsky_sr import BF16, Q8, tiny_vae

from localsr.core import kandinsky_sr
from localsr.core.model_catalog import PHOTO_CATALOG_BY_ID, PHOTO_MODEL_CATALOG
from localsr.image_models.kandinsky_sr import engine as E
from localsr.image_models.kandinsky_sr import lowmem

FLASH_ID = "kandinsky_imagesr_2_flash_q8"


def apple_mlx() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def flash_module():
    return importlib.import_module("localsr.image_models.kandinsky_sr.flash")


def tiny_flash_config():
    flash = flash_module()
    # Three blocks of different widths; the bridge comes before the second block (35 of 47 in
    # the release).
    return flash.FlashConfig(
        time_dim=16,
        model_dim=32,
        axes_dims=(4, 6, 6),
        layout=((2, 64), (2, 32), (4, 96)),
        bridge_block=1,
    )


def tiny_flash(seed: int = 0):
    flash = flash_module()
    torch.manual_seed(seed)
    model = flash.KandinskyImageSRFlashTransformer(tiny_flash_config())
    with torch.no_grad():
        for name, parameter in model.named_parameters():
            if "norm" in name:
                parameter.uniform_(0.75, 1.25)
            else:
                parameter.normal_(0.0, 0.08)
        for name, buffer in model.named_buffers():
            if "table" in name or "bias" in name:
                buffer.normal_(0.0, 0.08)
    return model.eval()


# ----- references (kandinsky-image-sr 1.2.0, fast.py) ------------------------------------------


def naive_neighbourhood(q, k, v, window):
    """Each query attends to the ``window`` x ``window`` keys NATTEN gives it: centred, shifted
    inwards at the borders (non-causal, dilation 1). q, k, v: (1, H, W, heads, d)."""
    _, height, width, heads, dim = q.shape
    out = torch.empty_like(q, dtype=torch.float32)
    for y in range(height):
        top = min(max(y - window // 2, 0), height - window)
        for x in range(width):
            left = min(max(x - window // 2, 0), width - window)
            keys = k[0, top : top + window, left : left + window].reshape(-1, heads, dim)
            values = v[0, top : top + window, left : left + window].reshape(-1, heads, dim)
            scores = torch.einsum("hd,nhd->hn", q[0, y, x].float(), keys.float()) / math.sqrt(dim)
            out[0, y, x] = torch.einsum("hn,nhd->hd", scores.softmax(-1), values.float())
    return out


def reference_window(height: int, width: int) -> int:
    window = min(31, height, width)
    return window - (1 - window % 2)


def reference_predict(model, latent, index):
    """fast.predict for a Flash model, at any widths: FP32 residual, BF16-rounded projections."""
    config = model.config
    dim = config.model_dim
    head = config.head_dim
    h, w = latent.shape[2] // 2, latent.shape[3] // 2
    # Kandinsky5VisualEmbeddings: 2 x 2 patches, flattened (row, column, channel).
    patches = latent.view(1, 1, 1, h, 2, w, 2, 16).permute(0, 1, 3, 5, 2, 4, 6, 7).flatten(4, 7)
    x = model.visual_embeddings.in_layer(patches).reshape(1, h * w, dim).float()
    t_pairs, h_pairs, w_pairs = (axis // 2 for axis in config.axes_dims)
    angles = torch.zeros((h, w, head // 2))
    angles[:, :, t_pairs : t_pairs + h_pairs] = torch.arange(h)[:, None, None] * torch.exp(
        (-math.log(10000) / h_pairs) * torch.arange(h_pairs, dtype=torch.float32)
    )
    angles[:, :, t_pairs + h_pairs :] = torch.arange(w)[None, :, None] * torch.exp(
        (-math.log(10000) / w_pairs) * torch.arange(w_pairs, dtype=torch.float32)
    )
    cosine, sine = angles.cos(), angles.sin()
    rope = torch.stack((cosine, -sine, sine, cosine), -1).view(1, h * w, 1, head // 2, 2, 2)

    def rotate(t, norm):
        t = F.rms_norm(t.float(), (head,), norm.weight.float(), eps=norm.eps).bfloat16()
        return (rope * t.float().unflatten(-1, (head // 2, 2)).unsqueeze(-2)).sum(-1).flatten(-2)

    def modulate(values, shift, scale):
        return (F.layer_norm(values, (dim,)) * (1 + scale.float()) + shift.float()).bfloat16()

    window = reference_window(h, w)
    for i, block in enumerate(model.visual_transformer_blocks):
        if i == config.bridge_block:
            x = x + model.bridge(x.bfloat16()).float() + model.bridge_bias
        m = block.visual_modulation_table.index_select(0, index).view(1, 1, -1).chunk(6, -1)
        bias = block.xattn_bias_table.index_select(0, index).view(1, 1, -1)
        attention = block.self_attention
        q, k, v = (
            p.reshape(1, h * w, -1, head)
            for p in attention.qkv(modulate(x, m[0], m[1])).chunk(3, -1)
        )
        q = rotate(q, attention.query_norm).bfloat16()
        k = rotate(k, attention.key_norm).bfloat16()
        y = naive_neighbourhood(*(t.unflatten(1, (h, w)) for t in (q, k, v.bfloat16())), window)
        y = attention.out_layer(y.bfloat16().reshape(1, h * w, -1))
        x = x + y.float() * m[2].float() + bias
        ff = block.feed_forward(modulate(x, m[3], m[4]))
        x = x + ff.float() * m[5].float()
    # Kandinsky5OutLayer.
    time = model.time_embed_table[index]
    shift, scale = model.out_layer.modulation.out_layer(F.silu(time)).unsqueeze(1).chunk(2, -1)
    x = x.reshape(1, 1, h, w, dim)
    x = F.layer_norm(x, (dim,)) * (scale.float()[:, None, None] + 1) + shift.float()[:, None, None]
    x = model.out_layer.out_layer(x)
    x = x.view(1, 1, h, w, -1, 1, 2, 2).permute(0, 1, 5, 2, 6, 3, 7, 4)
    return x.flatten(1, 2).flatten(2, 3).flatten(3, 4)


def reference_vae_grid(n, side, overlap):
    if n <= side:
        return [0], n
    count = 1 + math.ceil((n - side) / (side * (1 - overlap)))
    length = min(side, math.ceil((n + (count - 1) * side * overlap) / count / 16) * 16)
    return [round(i * (n - length) / (count - 1) / 16) * 16 for i in range(count)], length


def reference_wavelet(sr, ref):
    kernel = sr.new_tensor([0.25, 0.5, 0.25])
    kernel = torch.outer(kernel, kernel)[None, None].repeat(3, 1, 1, 1)
    delta = ref - sr
    for r in (1, 2, 4, 8, 16):
        delta = F.conv2d(F.pad(delta, (r,) * 4, mode="replicate"), kernel, dilation=r, groups=3)
    return (sr + delta).clamp_(0, 1)


# ----- the catalog ---------------------------------------------------------------------------


def test_the_catalog_pins_flash_q8_with_its_licences():
    flash = PHOTO_CATALOG_BY_ID[FLASH_ID]
    assert kandinsky_sr.photo_model(FLASH_ID) is flash
    assert flash.engine_kind == "kandinsky_sr" and flash.quantized and flash.scales == (1, 2, 4)
    assert flash.family == "kandinsky_imagesr_2_flash"
    assert flash.parameters[0] == "creativity"
    transformer, vae = flash.files[:2]
    assert transformer.filename == "Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf"
    assert transformer.size_bytes == 2_198_999_776
    assert transformer.sha256 == (
        "44cc74a132d8f06a570b2ec6954d8542772bf0b54e9314bf576a871991af80b9"
    )
    assert transformer.download_url.startswith(
        "https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF/resolve/"
        "4c1adf1eac12d9a48734c28583c834aa9fb77a6d/"
    )
    # The Flash repository ships the same FLUX.1-schnell VAE as the 4B one (SHA256SUMS).
    assert vae == Q8.files[1] == BF16.files[1]
    assert {item.license_name for item in flash.licenses} == {"MIT", "Apache-2.0"}
    assert all("/resolve/main/" not in file.download_url for file in flash.files)
    assert all("/blob/main/" not in item.url for item in flash.licenses)


def test_taef1_is_a_separate_pinned_mit_download():
    from localsr.core.model_catalog import KANDINSKY_TAEF1

    taef1 = KANDINSKY_TAEF1
    assert taef1.size_bytes == 9_848_636
    assert taef1.sha256 == "47a6c2bff850da04b267cab70fe3553fef57255eb9a8e76852baa0a87850e54d"
    assert taef1.download_url.startswith(
        "https://huggingface.co/madebyollin/taef1/resolve/b1b2d00e9e440cfbf3dedb34266864da86016ceb/"
    )
    assert taef1.license_name == "MIT"
    # Not part of any bundle: the 4B installs stay installed without it.
    for model in PHOTO_MODEL_CATALOG:
        assert taef1.filename not in {file.filename for file in model.files}


# ----- neighbourhood attention -----------------------------------------------------------------


@pytest.mark.parametrize(("height", "width"), [(5, 7), (31, 31), (33, 47), (48, 40), (64, 18)])
def test_blocked_neighbourhood_attention_matches_natten_windows(height, width):
    flash = flash_module()
    torch.manual_seed(height * width)
    q, k, v = (torch.randn(1, height, width, 2, 8) for _ in range(3))
    window = reference_window(height, width)
    got = flash.neighbourhood_attention(q, k, v)
    assert got.shape == q.shape
    assert torch.allclose(got.float(), naive_neighbourhood(q, k, v, window), atol=2e-5)


def test_neighbourhood_attention_never_builds_a_whole_score_matrix(monkeypatch):
    flash = flash_module()
    seen = []
    sdpa = F.scaled_dot_product_attention

    def record(query, key, value, attn_mask=None, **kwargs):
        seen.append(key.shape[-2])
        return sdpa(query, key, value, attn_mask=attn_mask, **kwargs)

    monkeypatch.setattr(flash.F, "scaled_dot_product_attention", record)
    q, k, v = (torch.randn(1, 96, 96, 1, 8) for _ in range(3))
    flash.neighbourhood_attention(q, k, v)
    # A 16 x 16 query block reads at most 46 x 46 keys, never the 9216 of the whole grid.
    assert seen and max(seen) <= 46 * 46


# ----- the Flash transformer -------------------------------------------------------------------


@pytest.mark.parametrize(("height", "width"), [(5, 7), (33, 47), (48, 40), (64, 18)])
def test_fused_fp16_attention_matches_natten_windows(height, width):
    flash = flash_module()
    torch.manual_seed(height + width)
    q, k, v = (torch.randn(1, height, width, 2, 8).half() for _ in range(3))
    window = reference_window(height, width)
    got = flash.blocked_neighbourhood_attention(q, k, v, window, fused=True)
    assert got.shape == q.shape and got.dtype == torch.float16
    expected = naive_neighbourhood(q.float(), k.float(), v.float(), window)
    assert torch.allclose(got.float(), expected, atol=4e-3)


def test_fused_fp16_attention_is_the_default_only_on_rocm(monkeypatch):
    flash = flash_module()
    q = torch.zeros(1, 4, 4, 1, 8, dtype=torch.float16)
    assert not flash._fused_fp16(q)  # CPU
    monkeypatch.setattr(torch.Tensor, "is_cuda", property(lambda self: True))
    monkeypatch.setattr(torch.version, "hip", "7.2.0")
    assert flash._fused_fp16(q)
    assert not flash._fused_fp16(q.float())
    monkeypatch.setattr(torch.version, "hip", None)
    assert not flash._fused_fp16(q)  # NVIDIA keeps SDPA's fused kernels


def test_q8_linear_in_token_pieces_gives_the_same_rows():
    torch.manual_seed(3)
    layer = E.Q8Linear(64, 16, torch.float32)
    layer.qweight = torch.randint(-127, 128, (16, 64), dtype=torch.int8)
    layer.scales = (torch.rand(16, 2) * 0.01).half()
    layer.bias = torch.nn.Parameter(torch.randn(16), requires_grad=False)
    x = torch.randn(1, 37, 64)
    whole = layer(x)
    layer.token_chunk = 8
    # Apple Accelerate SGEMM accumulates 8-row chunks in a different order from 37 rows
    # (a few 1e-6 on outputs near ±10, matching exact FP64 within 6e-6 on both paths).
    assert torch.allclose(layer(x), whole, rtol=1e-5, atol=1e-5)


def test_fp16_flash_with_an_fp32_vae_lowers_only_the_decoder(monkeypatch):
    # ROCm cards without native BF16 (kandinsky_sr._resolve_dtypes): FP16 compute, FP32 VAE.
    flash = flash_module()
    model = tiny_flash(1).half()
    model.extra = E.Q8Linear(32, 8, torch.float16)
    pipeline = flash.KandinskyImageSRFlash(
        model, tiny_vae(), torch.device("cpu"), torch.float16, torch.float32, vae_side=64
    )
    assert pipeline.vae_dtype == torch.float32 and pipeline.decode_dtype == torch.float16
    assert {p.dtype for p in pipeline.vae.decoder.parameters()} == {torch.float16}
    assert {p.dtype for p in pipeline.vae.encoder.parameters()} == {torch.float32}
    assert model.extra.token_chunk is None  # pieces only on ROCm
    monkeypatch.setattr(torch.version, "hip", "7.2.0")
    pipeline.device = torch.device("cuda", 0)
    pipeline._fit_fp16()
    assert model.extra.token_chunk == flash.FP16_LINEAR_TOKENS
    # FP16 with an FP16 VAE (NVIDIA) and FP32 keep the dtypes they were given.
    nvidia = flash.KandinskyImageSRFlash(
        tiny_flash(1).half(),
        tiny_vae().half(),
        torch.device("cpu"),
        torch.float16,
        torch.float16,
        vae_side=64,
    )
    assert nvidia.decode_dtype == torch.float16
    plain = tiny_flash_pipeline()
    assert plain.decode_dtype == torch.float32
    assert {p.dtype for p in plain.vae.decoder.parameters()} == {torch.float32}


def test_flash_blocks_have_their_own_widths_and_a_bridge():
    model = tiny_flash()
    shapes = model.state_dict()
    assert shapes["visual_transformer_blocks.0.self_attention.qkv.weight"].shape == (96, 32)
    assert shapes["visual_transformer_blocks.1.self_attention.out_layer.weight"].shape == (32, 32)
    assert shapes["visual_transformer_blocks.2.feed_forward.in_layer.weight"].shape == (96, 32)
    assert shapes["bridge.weight"].shape == (32, 32) and shapes["bridge_bias"].shape == (32,)
    assert "visual_transformer_blocks.0.self_attention.to_query.weight" not in shapes


@pytest.mark.parametrize(("height", "width"), [(16, 16), (24, 40), (72, 66)])
def test_flash_transformer_matches_the_release_predict(height, width):
    model = tiny_flash(3)
    latent = torch.randn(1, 1, height, width, 16).bfloat16()
    index = torch.tensor([19])
    with torch.no_grad(), torch.autocast("cpu", dtype=torch.bfloat16):
        got = model(latent, index)
        expected = reference_predict(model, latent, index)
    assert got.shape == (1, 1, height, width, 16)
    assert torch.allclose(got.float(), expected.float(), atol=0.02, rtol=0.02)
    # One BF16 rounding apart at most, on average much closer.
    assert (got.float() - expected.float()).abs().mean() < 2e-3


def test_flash_transformer_runs_any_latent_size_but_needs_even_sides():
    model = tiny_flash()
    with torch.no_grad():
        assert model(torch.randn(1, 1, 12, 20, 16), torch.tensor([0])).shape == (1, 1, 12, 20, 16)
        with pytest.raises(ValueError, match="even"):
            model(torch.randn(1, 1, 12, 21, 16), torch.tensor([0]))


def write_flash_gguf(path, model, architecture="kandinsky-imagesr"):
    from test_kandinsky_sr import write_tiny_gguf

    return write_tiny_gguf(path, model, architecture=architecture)


def test_gguf_loader_builds_the_flash_layout_and_keeps_q8_blocks(tmp_path):
    original = tiny_flash(5)
    path = tmp_path / "flash.gguf"
    dequantized = write_flash_gguf(path, original)
    config = tiny_flash_config()
    loaded = E.load_gguf_transformer(path, torch.device("cpu"), torch.float32, config=config)
    layers = [module for module in loaded.modules() if isinstance(module, E.Q8Linear)]
    # qkv, out, two feed-forward layers per block; embeddings, bridge and output layer.
    assert len(layers) == 4 * len(config.layout) + 3
    reference = tiny_flash(5)
    reference.load_state_dict(
        {name: torch.from_numpy(np.asarray(v)) for name, v in dequantized.items()}
    )
    latent = torch.randn(1, 1, 20, 18, 16)
    index = torch.tensor([4])
    with torch.no_grad():
        assert torch.allclose(loaded(latent, index), reference(latent, index), atol=1e-4)


def test_safetensors_loader_builds_the_flash_layout(tmp_path):
    from safetensors.torch import save_file

    original = tiny_flash(6)
    path = tmp_path / "flash.safetensors"
    save_file({name: tensor.contiguous() for name, tensor in original.state_dict().items()}, path)
    loaded = E.load_safetensors_transformer(
        path, torch.device("cpu"), torch.float32, config=tiny_flash_config()
    )
    latent = torch.randn(1, 1, 8, 8, 16)
    index = torch.tensor([2])
    with torch.no_grad():
        assert torch.allclose(loaded(latent, index), original(latent, index), atol=1e-6)


# ----- the shared latent pipeline -------------------------------------------------------------


@pytest.mark.parametrize("n", [496, 1024, 1040, 2048, 3008, 4096, 6000])
def test_vae_patches_follow_the_release_grid(n):
    flash = flash_module()
    assert flash.vae_grid(n, 1024, 0.25) == reference_vae_grid(n, 1024, 0.25)


def test_wavelet_correction_matches_the_release():
    flash = flash_module()
    torch.manual_seed(1)
    sr, ref = torch.rand(1, 3, 70, 90), torch.rand(1, 3, 70, 90)
    assert torch.allclose(flash.wavelet_correct(sr, ref), reference_wavelet(sr, ref), atol=1e-6)


class IdentityFlash(torch.nn.Module):
    """A transformer predicting no flow: the corrected latent is the encoded one."""

    def __init__(self) -> None:
        super().__init__()
        self.config = tiny_flash_config()

    def timestep_index(self, timestep):
        return 0

    def forward(self, latent, index):
        return torch.zeros_like(latent)


def tiny_flash_pipeline(transformer=None, side=64):
    flash = flash_module()
    return flash.KandinskyImageSRFlash(
        transformer or IdentityFlash(),
        tiny_vae(),
        torch.device("cpu"),
        torch.float32,
        torch.float32,
        vae_side=side,
    )


def test_flash_runs_the_whole_photo_through_one_transformer_call():
    calls = []
    model = tiny_flash(2)
    original = model.forward

    def counted(latent, index):
        calls.append(tuple(latent.shape))
        return original(latent, index)

    model.forward = counted
    pipeline = tiny_flash_pipeline(model, side=64)
    image = torch.rand(3, 40, 56)
    rows = []
    done = []
    pipeline.run(image, 2, 4, rows=lambda r: rows.append(r), tile_done=done.append)
    # 80 x 112 output, padded to 496 (the release's minimum), one latent of 62 x 62.
    assert calls == [(1, 1, 62, 62, 16)]
    out = torch.cat([r.pixels for r in sorted(rows, key=lambda r: r.top)], dim=1)
    assert out.shape == (3, 80, 112)
    assert done and done[-1].index == done[-1].total


def test_flash_blends_vae_patches_like_the_release():
    flash = flash_module()
    torch.manual_seed(0)
    picture = torch.rand(1, 3, 160, 208)

    def fn(tensor):  # a 'decoder' that differs per patch, so the blend weights decide
        return tensor.mean() + tensor

    expected_ys, th = reference_vae_grid(160, 64, 0.25)
    expected_xs, tw = reference_vae_grid(208, 64, 0.25)
    acc = torch.zeros(1, 3, 160, 208)
    weights = torch.zeros(1, 1, 160, 208)
    for y in expected_ys:
        for x in expected_xs:
            t = fn(picture[..., y : y + th, x : x + tw])
            wy = 0.5 - 0.5 * torch.cos(2 * math.pi * torch.arange(th) / th)
            wx = 0.5 - 0.5 * torch.cos(2 * math.pi * torch.arange(tw) / tw)
            if y == 0:
                wy[: th // 2] = 1
            if y + th == 160:
                wy[th // 2 :] = 1
            if x == 0:
                wx[: tw // 2] = 1
            if x + tw == 208:
                wx[tw // 2 :] = 1
            win = wy[:, None] * wx[None, :]
            acc[..., y : y + th, x : x + tw] += t * win
            weights[..., y : y + th, x : x + tw] += win
    expected = acc / weights.clamp_min(1e-8)
    got = flash.vae_pass(fn, picture, 64, 0.25, encode=False, scale=1)
    assert torch.allclose(got, expected, atol=1e-5)


# ----- TAEF1 -----------------------------------------------------------------------------------


def tiny_taef1():
    from diffusers import AutoencoderTiny

    torch.manual_seed(2)
    return AutoencoderTiny(
        encoder_block_out_channels=(8, 8, 8, 8),
        decoder_block_out_channels=(8, 8, 8, 8),
        latent_channels=16,
    ).eval()


def test_taef1_uses_the_flux_latent_api_of_the_release():
    """pipeline.use_taef1: TAEF1 latents are FLUX's (z - shift) * scale, the pipeline's z * scale."""
    pipeline = tiny_flash_pipeline()
    tiny = tiny_taef1()
    pipeline.use_fast_autoencoder(tiny)
    pixels = torch.rand(1, 3, 64, 64)
    with torch.no_grad():
        latent = pipeline._encode(pixels)
        expected = tiny.encode(pixels * 2 - 1).latents.float() + 0.1159 * 0.3611
        assert torch.allclose(latent, expected, atol=1e-6)
        decoded = pipeline._decode(latent)
        raw = tiny.decode(latent - 0.1159 * 0.3611).sample.float()
        assert torch.allclose(decoded, (raw.clamp(-1, 1) + 1) * 0.5, atol=1e-6)


def test_taef1_works_for_the_four_billion_tiles_too():
    from test_kandinsky_sr import tiny_pipeline

    pipeline = tiny_pipeline()
    pipeline.use_fast_autoencoder(tiny_taef1())
    rows = []
    pipeline.run(torch.rand(3, 40, 40), 1, 4, rows=lambda r: rows.append(r))
    assert sum(r.pixels.shape[1] for r in rows) == 40


def test_taef1_loader_builds_the_pinned_config(tmp_path):
    from diffusers import AutoencoderTiny
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_sr.engine import TAEF1_CONFIG, load_taef1

    reference = AutoencoderTiny(**TAEF1_CONFIG)
    path = tmp_path / "taef1.safetensors"
    save_file({k: v.contiguous() for k, v in reference.state_dict().items()}, path)
    loaded = load_taef1(path, torch.device("cpu"), torch.float32)
    assert isinstance(loaded, AutoencoderTiny)
    assert loaded.config.latent_channels == 16


# ----- MLX -------------------------------------------------------------------------------------


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
@pytest.mark.parametrize(("height", "width"), [(7, 9), (40, 33), (64, 48)])
def test_mlx_neighbourhood_attention_matches_torch(height, width):
    import mlx.core as mx

    mlx_flash = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_flash")
    torch.manual_seed(7)
    q, k, v = (torch.randn(1, height, width, 2, 8) for _ in range(3))
    expected = naive_neighbourhood(q, k, v, reference_window(height, width))
    got = mlx_flash.neighbourhood_attention(*(mx.array(t.numpy()) for t in (q, k, v)))
    assert np.allclose(np.array(got.astype(mx.float32)), expected.numpy(), atol=1e-4)


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_mlx_flash_dit_matches_torch():
    import mlx.core as mx

    mlx_flash = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_flash")
    model = tiny_flash(11)
    weights = {
        name: mx.array(tensor.float().numpy()).astype(
            mx.float32 if E.keeps_fp32(name) or name == "bridge_bias" else mx.bfloat16
        )
        for name, tensor in model.state_dict().items()
    }
    latent = torch.randn(1, 1, 36, 44, 16).bfloat16()
    with torch.no_grad(), torch.autocast("cpu", dtype=torch.bfloat16):
        expected = model(latent, torch.tensor([9])).float().numpy()
    got = mlx_flash.MLXFlashDiT(tiny_flash_config(), weights)(
        mx.array(latent.float().numpy()).astype(mx.bfloat16), 9
    )
    got = np.array(got.astype(mx.float32))
    assert got.shape == expected.shape
    assert np.abs(got - expected).max() < 0.05
    assert np.abs(got - expected).mean() < 4e-3


@pytest.mark.parametrize("device", ["mps", "cuda", "cpu"])
def test_flash_memory_plan_requires_resident_blocks(device):
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    choice = kandinsky_sr.choose_memory_plan(model, device, 16 * 2**30, "test")
    assert choice.plan.is_resident
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.choose_memory_plan(model, device, 3 * 2**30, "test")


@pytest.mark.parametrize(
    ("side", "card_gib"),
    [(4096, 8.38), (6144, 13.81), (8192, 21.41)],
)
def test_flash_need_follows_the_release_cards_bf16_peaks(side, card_gib):
    # https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash: peak PyTorch allocation
    # of Flash BF16 at x4 on an H100. LocalSR charges that plus its margin on CUDA/ROCm.
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    need = kandinsky_sr._flash_resident_need(model, "cuda", "bf16", (side, side))
    work = (need - kandinsky_sr.FLASH_MARGIN_BYTES) / 2**30
    assert work == pytest.approx(card_gib, abs=0.02)
    # A Mac also pays for the CPU side of the whole result; FP32 weights double the fixed part
    # only (the per-pixel rise measured on the Radeon VII matched the BF16 slope).
    assert kandinsky_sr._flash_resident_need(model, "mps", "bf16", (side, side)) > need
    fp32 = kandinsky_sr._flash_resident_need(model, "cuda", "fp32", (side, side))
    assert fp32 == need + kandinsky_sr.FLASH_FIXED_BYTES


# LocalSR's real-weight run (lane 491; Radeon VII 16 GB, ROCm, x2/x4, Creativity 4): result
# (height, width), PyTorch reserved peak and per-process KFD peak in GiB. FP32 is the precision
# setting's dtype there; BF16 ran emulated; FP16 (the default there, FP32 encoder, FP16 decoder) is
# charged the BF16 line. Notes/080-work/queue/491-kandinsky-flash/realweights and optimise.
FLASH_MEASURED_PEAKS = {
    "fp16": [
        ((1024, 1024), 6.10, 6.49),
        ((2048, 2048), 4.54, 4.93),
        ((4096, 4096), 8.72, 9.18),
    ],
    "bf16": [
        ((1024, 1024), 6.00, 6.38),
        ((2048, 2048), 5.20, 5.62),
        ((4096, 4096), 8.69, 9.11),
    ],
    "fp32": [
        ((1024, 1024), 6.73, 7.11),
        ((1352, 2048), 6.48, 6.87),
        ((1536, 1536), 6.62, 7.02),
        ((2048, 2048), 7.38, 7.77),
        ((2704, 4096), 9.13, 9.54),
        ((3072, 3072), 10.89, 11.29),
        ((4096, 4096), 10.73, 11.15),
    ],
}


@pytest.mark.parametrize(
    ("dtype", "shape", "reserved_gib", "kfd_gib"),
    [(dtype, *row) for dtype, rows in FLASH_MEASURED_PEAKS.items() for row in rows],
)
def test_flash_need_covers_localsrs_measured_peaks(dtype, shape, reserved_gib, kfd_gib):
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    need = kandinsky_sr._flash_resident_need(model, "cuda", dtype, shape) / 2**30
    assert need >= reserved_gib
    assert need >= kfd_gib


def test_flash_fp32_4096_fits_a_16_gb_card_and_the_floor_needs_12_gb(monkeypatch):
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    gib = 2**30
    # FP32 is the precision setting's choice; by default cards without native BF16 run Flash
    # in FP16 (test_kandinsky_flash_platforms.py).
    monkeypatch.setattr(kandinsky_sr, "_is_rocm", lambda: True)
    # The forced 4096 px run peaked at 11.15 GiB; the old doubled line charged 18.3 GiB.
    choice = kandinsky_sr.choose_memory_plan(
        model, "cuda", 16 * gib, "test", compute_dtype="fp32", output_shape=(4096, 4096)
    )
    assert choice.need_bytes < 15 * gib
    kandinsky_sr.admit(
        model,
        "cuda",
        "fp32",
        cuda_free=16 * gib,
        cuda_total=16 * gib,
        cuda_bf16=False,
        ram_free=32 * gib,
        output_shape=(4096, 4096),
    )
    floor = kandinsky_sr._flash_resident_need(model, "cuda", "fp32")
    assert 10 * gib < floor < 11 * gib
    with pytest.raises(kandinsky_sr.KandinskyRefused) as refused:
        kandinsky_sr.admit(
            model,
            "cuda",
            "fp32",
            cuda_free=int(7.5 * gib),
            cuda_total=8 * gib,
            cuda_bf16=False,
            ram_free=32 * gib,
            output_shape=(1024, 1024),
        )
    assert str(refused.value).endswith(kandinsky_sr.FLASH_SMALL_CARD_ADVICE)
    kandinsky_sr.admit(
        model,
        "cuda",
        "fp32",
        cuda_free=int(11.2 * gib),
        cuda_total=12 * gib,
        cuda_bf16=False,
        ram_free=32 * gib,
        output_shape=(2048, 2048),
    )


@pytest.mark.parametrize(("hip", "gemm"), [("7.2", None), ("7.2", "0"), (None, None)])
@pytest.mark.parametrize("card", [8, 10, 12, 16])
@pytest.mark.parametrize("side", [1024, 4096])
def test_flash_im2col_admission_matches_preview(monkeypatch, hip, gemm, card, side):
    from test_kandinsky_sr_turing_fp32 import _patch_fake_gpu

    gib = 2**30
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    device = "cuda:0"
    _patch_fake_gpu(
        monkeypatch,
        hip=hip,
        devices={0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200")},
    )
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    if gemm:
        monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", gemm)
    active = bool(hip and not gemm)
    floor = int(9.75 * gib) if active else int(4.04 * gib) + int(2.75 * gib)
    reference = int(4.04 * gib) + int(1.5 * gib) + 278 * 4096**2
    need = floor if side == 1024 else reference
    assert kandinsky_sr._smallest_cuda_plan_need_bytes(model, "bf16", None) == floor
    assert kandinsky_sr.bundle_peak_bytes(model, "cuda", compute_dtype=torch.bfloat16) == reference
    headroom = reference - kandinsky_sr.bundle_weights_bytes(model)
    keep = dict(loaded_device=torch.device(device), cuda_bf16=True, empty_cache=lambda _: None)
    assert kandinsky_sr.can_keep_resident(model, device, "auto", free_memory=headroom, **keep)
    assert not kandinsky_sr.can_keep_resident(
        model, device, "auto", free_memory=headroom - 1, **keep
    )
    shape = (side, side)
    budget = card * gib
    (entry,) = kandinsky_sr.preview_photo_plans(
        device,
        model_ids=[FLASH_ID],
        output_shape=shape,
        total_ram=32 * gib,
        ram_free=16 * gib,
        device_total=budget,
        device_free=budget,
    )
    admit = dict(cuda_total=budget, cuda_free=budget, ram_free=16 * gib, output_shape=shape)
    choose = dict(compute_dtype="bf16", output_shape=shape)
    assert entry["admitted"] == (budget >= need)
    if budget < need:
        installed = budget < floor
        assert entry["reason_code"] == ("installed_gpu_too_small" if installed else "busy_gpu")
        assert entry["required_bytes"] == (floor if installed else need)
        with pytest.raises(
            kandinsky_sr.KandinskyRefused, match="GPU memory" if installed else "graphics memory"
        ):
            kandinsky_sr.admit(model, device, "auto", **admit)
        with pytest.raises(kandinsky_sr.KandinskyRefused, match="graphics memory"):
            kandinsky_sr.choose_memory_plan(model, device, budget, "test", **choose)
        return
    admitted = kandinsky_sr.admit(model, device, "auto", **admit)
    assert admitted.compute_dtype == torch.bfloat16
    choice = kandinsky_sr.choose_memory_plan(model, device, budget, "test", **choose)
    assert choice.need_bytes == entry["required_bytes"] == need
    assert choice.plan == lowmem.LowMemoryPlan(vae_tile=512 if active else None)
    assert entry["plan"] == str(choice.plan)
    assert entry["runs_in_parts"] == entry["may_change_seams"] == active
    assert not entry["uses_host_ram"]
    with pytest.raises(kandinsky_sr.KandinskyRefused) as refused:
        kandinsky_sr.admit(model, device, "auto", **{**admit, "cuda_free": need - 1})
    assert str(refused.value) == kandinsky_sr._graphics_memory_refusal(
        model, need, need - 1, at_floor=active and side == 1024
    )


@pytest.mark.parametrize("dtype", ["fp16", "fp32"])
def test_flash_im2col_forced_precision_and_retry(monkeypatch, dtype):
    from test_kandinsky_sr_turing_fp32 import _patch_fake_gpu

    _patch_fake_gpu(
        monkeypatch,
        hip="7.2",
        devices={0: SimpleNamespace(major=12, minor=0, gcnArchName="gfx1200")},
    )
    monkeypatch.setenv(kandinsky_sr.KANDINSKY_SR_CUDA_DTYPE_ENV, dtype)
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    gib = 2**30
    device = "cuda:0"
    adm = kandinsky_sr.admit(
        model,
        device,
        "auto",
        cuda_total=16 * gib,
        cuda_free=16 * gib,
        ram_free=16 * gib,
        output_shape=(1024, 1024),
    )
    assert adm.vae_dtype == torch.float32 and adm.compute_dtype == E.COMPUTE_DTYPES[dtype]
    choice = kandinsky_sr.choose_memory_plan(
        model, device, 16 * gib, "test", compute_dtype=adm.compute_dtype, output_shape=(1024, 1024)
    )
    assert choice.plan.vae_tile == 512
    assert choice.need_bytes == int(9.75 * gib) + kandinsky_sr.FLASH_FIXED_BYTES
    pipeline = flash_module().KandinskyImageSRFlash(
        IdentityFlash(), tiny_vae(), torch.device("cpu"), adm.compute_dtype, adm.vae_dtype
    )
    lowmem.apply_plan(pipeline, choice.plan)
    assert pipeline.decode_dtype == adm.compute_dtype
    with pipeline.in_fp32():
        assert pipeline.decode_dtype == torch.float32
        assert pipeline.plan(256, 256, 4).count == 19
    assert pipeline.decode_dtype == adm.compute_dtype
    monkeypatch.setenv("MIOPEN_DEBUG_CONV_GEMM", "0")
    normal = kandinsky_sr.choose_memory_plan(
        model, device, 16 * gib, "test", compute_dtype=adm.compute_dtype, output_shape=(1024, 1024)
    )
    assert normal.plan.is_resident
    assert normal.need_bytes == int(4.04 * gib) * (2 if dtype == "fp32" else 1) + int(2.75 * gib)


def test_flash_im2col_patch_execution(monkeypatch, tmp_path):
    from safetensors.torch import save_file

    monkeypatch.setattr(torch.version, "hip", "7.2")
    monkeypatch.delenv("MIOPEN_DEBUG_CONV_GEMM", raising=False)
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    choice = kandinsky_sr.choose_memory_plan(
        model, "cuda:0", 16 * 2**30, "test", compute_dtype="bf16", output_shape=(1024, 1024)
    )
    assert choice.plan.vae_tile == 512
    # Run the selected plan with real tiny weights and the normal bundle loader on CPU.
    transformer, vae = tmp_path / "flash.gguf", tmp_path / "vae.safetensors"
    config = tiny_flash_config()

    class TinyFlashConfig(flash_module().FlashConfig):
        def __init__(self):
            super().__init__(**vars(config))

    write_flash_gguf(transformer, tiny_flash())
    tiny = tiny_vae()
    save_file(tiny.state_dict(), vae)
    monkeypatch.setattr(flash_module(), "FlashConfig", TinyFlashConfig)
    monkeypatch.setattr(E, "VAE_CONFIG", dict(tiny.config))
    pipeline = E.load_bundle(
        transformer,
        vae,
        quantized=True,
        device=torch.device("cpu"),
        compute_dtype=torch.float32,
        vae_dtype=torch.float32,
        flash=True,
        plan=choice.plan,
    )
    assert pipeline.vae_side == 512 and not pipeline.vae_tiled
    assert pipeline.plan(4096, 4096, 1).patch_width <= 512
    encoded, predicted, decoded, started, done, rows = [], [], [], [], [], []
    pipeline.vae.encoder.register_forward_pre_hook(
        lambda _, args: encoded.append(args[0].shape[-2:])
    )
    pipeline.transformer.register_forward_pre_hook(lambda _, args: predicted.append(args[0].shape))
    pipeline.vae.decoder.register_forward_pre_hook(
        lambda _, args: decoded.append(args[0].shape[-2:])
    )
    plan = pipeline.run(
        torch.rand(3, 256, 256),
        4,
        4,
        rows=rows.append,
        tile_done=done.append,
        tile_started=lambda step, total: started.append((step, total)),
    )
    assert encoded == [(432, 432)] * 9
    assert predicted == [(1, 1, 128, 128, 16)]
    assert decoded == [(54, 54)] * 9
    assert plan.count == 19
    assert started == [(i, 19) for i in range(19)]
    assert [tile.index for tile in done] == list(range(11, 20))
    assert rows[0].pixels.shape == (3, 1024, 1024)
    assert torch.isfinite(rows[0].pixels).all()


def test_flash_memory_refusals_point_to_a_smaller_scale_or_the_tiled_4b():
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    gib = 2**30
    with pytest.raises(kandinsky_sr.KandinskyRefused) as refused:
        kandinsky_sr.choose_memory_plan(
            model, "cuda", 8 * gib, "test", compute_dtype="bf16", output_shape=(8192, 8192)
        )
    message = str(refused.value)
    assert "Faithful" not in message
    assert message.endswith(
        "Close other programs that use it. " + kandinsky_sr.FLASH_SMALLER_ADVICE
    )
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="Mac") as refused:
        kandinsky_sr.admit(
            model, "mps", "auto", total_ram=24 * gib, mps_free=14 * gib, output_shape=(8192, 8192)
        )
    assert str(refused.value).endswith(kandinsky_sr.FLASH_SMALLER_ADVICE)


def test_flash_need_grows_with_the_result_and_gates_an_8_gb_card():
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    gib = 2**30
    floor = kandinsky_sr._flash_resident_need(model, "cuda", "bf16")
    # The smallest result is decoded in one VAE pass (6.38 GiB measured at 1024 px) and still
    # fits the 7.5 GiB an 8 GB card usually has free.
    assert 6 * gib < floor < 7 * gib
    assert floor < 7.5 * gib < model.min_vram_gb * gib
    # The smallest result is the release's padded 496 px square.
    assert floor == kandinsky_sr._flash_resident_need(model, "cuda", "bf16", (100, 80))
    budget = int(7.5 * gib)
    choice = kandinsky_sr.choose_memory_plan(
        model, "cuda", budget, "test", compute_dtype="bf16", output_shape=(2048, 2048)
    )
    assert choice.plan.is_resident and choice.need_bytes < budget
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="graphics memory"):
        kandinsky_sr.choose_memory_plan(
            model, "cuda", budget, "test", compute_dtype="bf16", output_shape=(4096, 4096)
        )
    with pytest.raises(kandinsky_sr.KandinskyRefused):
        kandinsky_sr.admit(
            model,
            "cuda",
            "auto",
            cuda_free=budget,
            cuda_total=8 * gib,
            cuda_bf16=True,
            ram_free=32 * gib,
            output_shape=(4096, 4096),
        )
    kandinsky_sr.admit(
        model,
        "cuda",
        "auto",
        cuda_free=budget,
        cuda_total=8 * gib,
        cuda_bf16=True,
        ram_free=32 * gib,
        output_shape=(2048, 2048),
    )
    # The Mac's gate: a 4096 px result fits a 24 GB Mac's usual free memory, an 8192 px one not.
    kandinsky_sr.admit(
        model, "mps", "auto", total_ram=24 * gib, mps_free=14 * gib, output_shape=(4096, 4096)
    )
    with pytest.raises(kandinsky_sr.KandinskyRefused, match="Mac"):
        kandinsky_sr.admit(
            model, "mps", "auto", total_ram=24 * gib, mps_free=14 * gib, output_shape=(8192, 8192)
        )


def test_flash_preview_plans_size_the_need_by_the_result():
    model = PHOTO_CATALOG_BY_ID[FLASH_ID]
    gib = 2**30

    def entry(shape):
        (result,) = kandinsky_sr.preview_photo_plans(
            "cuda:0",
            output_shape=shape,
            model_ids=[FLASH_ID],
            total_ram=32 * gib,
            ram_free=24 * gib,
            device_total=8 * gib,
            device_free=int(7.5 * gib),
        )
        return result

    if kandinsky_sr.runtime_issue() is not None:
        pytest.skip("the Kandinsky runtime is not installed")
    small, large = entry((2048, 2048)), entry((4096, 4096))
    assert small["admitted"] and not large["admitted"]
    assert large["required_bytes"] > small["required_bytes"] > 5 * gib
    assert large["required_bytes"] >= kandinsky_sr._flash_resident_need(
        model, "cuda", "bf16", (4096, 4096)
    )


def test_a_flash_job_admits_and_loads_for_its_result_size(tmp_path, monkeypatch):
    from test_kandinsky_sr import job_data, make_runner, write_photo

    source = tmp_path / "in.png"
    write_photo(source, width=24, height=20)
    pipeline = tiny_flash_pipeline(side=496)
    runner, emitted, _ = make_runner(monkeypatch, tmp_path, pipeline)
    shapes = []
    admit, load = kandinsky_sr.admit, kandinsky_sr.load

    def admit_spy(*args, **kwargs):
        shapes.append(("admit", kwargs.get("output_shape")))
        return admit(*args, **kwargs)

    def load_spy(*args, **kwargs):
        shapes.append(("load", kwargs.get("output_shape")))
        return load(*args, **kwargs)

    monkeypatch.setattr(kandinsky_sr, "admit", admit_spy)
    monkeypatch.setattr(kandinsky_sr, "load", load_spy)
    runner.run("k1", job_data(tmp_path, source, scale=2, model_id=FLASH_ID))
    from localsr.protocol.messages import JobCompleted

    assert any(isinstance(message, JobCompleted) for message in emitted)
    assert shapes == [("admit", (40, 48)), ("load", (40, 48))]


@pytest.mark.parametrize("model_id", [Q8.model_id, FLASH_ID])
@pytest.mark.parametrize("patch_preview", [False, True])
def test_optional_fast_decoder_is_scoped_to_preview_and_released(
    model_id, patch_preview, tmp_path, monkeypatch
):
    from test_kandinsky_sr import job_data, make_runner, tiny_pipeline, write_photo

    source = tmp_path / "in.png"
    write_photo(source, width=20, height=20)
    pipeline = tiny_flash_pipeline(side=496) if model_id == FLASH_ID else tiny_pipeline()
    runner, emitted, _ = make_runner(monkeypatch, tmp_path, pipeline)
    runner.patch_preview = patch_preview
    tiny = tiny_taef1()
    seen = []

    def load_preview_decoder(*_args):
        seen.append("loaded")
        return tiny

    monkeypatch.setattr(kandinsky_sr, "fast_preview_decoder", load_preview_decoder)
    data = job_data(
        tmp_path, source, scale=1, params={"fast_preview_decoder": True}, model_id=model_id
    )
    runner.run("k1", data)
    from localsr.protocol.messages import JobCompleted

    assert any(isinstance(message, JobCompleted) for message in emitted)
    assert seen == (["loaded"] if patch_preview else [])
    assert pipeline.fast_autoencoder is None


@pytest.mark.skipif(not apple_mlx(), reason="MLX Metal is packaged for Apple Silicon")
def test_flash_mlx_cache_converts_and_loads_per_block_q8(tmp_path):
    import mlx.core as mx

    cache = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_cache")
    mlx_dit = importlib.import_module("localsr.image_models.kandinsky_sr.mlx_dit")
    path = tmp_path / "flash.gguf"
    write_flash_gguf(path, tiny_flash(17))
    config = tiny_flash_config()
    converted = cache.prepare(path, config=config)
    weights = mx.load(str(converted))
    assert weights["visual_transformer_blocks.0.self_attention.qkv.weight"].dtype == mx.uint32
    assert weights["bridge_bias"].dtype == mx.float32
    assert cache.prepare(path, config=config) == converted
    adapter = mlx_dit.TorchMLXDiT(config, converted)
    latent = torch.randn(1, 1, 16, 20, 16).bfloat16()
    with torch.no_grad():
        result = adapter(latent, torch.tensor([9]))
    assert result.shape == latent.shape
    assert torch.isfinite(result).all()
