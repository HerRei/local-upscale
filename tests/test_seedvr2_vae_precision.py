"""Opt-in tiled VAE FP16 route must keep the RC2 fallback and memory plan."""

from types import SimpleNamespace

import pytest
import torch
from omegaconf import OmegaConf

from localsr.video_models.seedvr2.vendor.core.infer import VideoDiffusionInfer
from localsr.video_models.seedvr2.vendor.utils.debug import Debug


def test_fp16_vae_is_opt_in_and_requires_successful_probe(monkeypatch):
    from localsr.video_models.seedvr2 import vae_precision

    device = torch.device("mps")
    monkeypatch.setattr(vae_precision, "_probe_fp16", lambda _: True)
    monkeypatch.delenv("LSR_SEEDVR2_VAE_FP16", raising=False)
    assert not vae_precision.use_fp16_vae(device)
    monkeypatch.setenv("LSR_SEEDVR2_VAE_FP16", "1")
    assert vae_precision.use_fp16_vae(device)
    assert not vae_precision.use_fp16_vae(torch.device("cpu"))
    monkeypatch.setattr(vae_precision, "_probe_fp16", lambda _: False)
    assert not vae_precision.use_fp16_vae(device)


@pytest.mark.parametrize("stage", ["vae_encode", "vae_decode"])
def test_direct_fp16_retries_in_original_dtype_and_stays_disabled(stage):
    vae = torch.nn.Module()
    vae.conv = torch.nn.Conv3d(1, 1, 1, bias=False).half()
    vae.conv.weight.data.fill_(400)
    observed = []

    def forward(value, **_kwargs):
        result = vae.conv(value)
        observed.append(result.dtype)
        return SimpleNamespace(latent=result, sample=result)

    vae.encode = vae.decode = forward
    config = OmegaConf.create({"vae": {"dtype": "float16", "scaling_factor": 1, "grouping": False}})
    runner = VideoDiffusionInfer(config, Debug(enabled=False))
    runner.vae = vae
    runner._vae_direct_fp16 = True
    runner._compute_dtype = torch.bfloat16
    runner._vae_device = torch.device("cpu")  # exercise retry logic without a GPU
    sample = torch.full((1, 1, 1, 1), 400.0, dtype=torch.bfloat16)
    process = getattr(runner, stage)
    assert torch.isfinite(process([sample])[0]).all()
    assert observed == [torch.float16, torch.bfloat16]
    assert runner.config.vae.dtype == "bfloat16"
    assert not runner._vae_direct_fp16
    assert torch.isfinite(process([sample])[0]).all()
    assert observed[-1] == torch.bfloat16


def test_streamed_tiles_blend_each_temporal_slice_without_concatenating():
    from localsr.video_models.seedvr2.vendor.models.video_vae_v3.modules.attn_video_vae import (
        VideoAutoencoderKL,
    )

    def decode(z):
        return z.repeat_interleave(2, -2).repeat_interleave(2, -1)

    vae = SimpleNamespace(
        debug=None,
        spatial_downsample_factor=2,
        temporal_downsample_factor=1,
        use_slicing=True,
        slicing_latent_min_size=1,
        slicing_decode=decode,
        _localsr_stream_decode=False,
        iter_decode_slices=lambda z: (decode(frame) for frame in z.split(1, dim=2)),
    )
    latent = torch.randn(1, 3, 5, 9, 9)
    expected = VideoAutoencoderKL.tiled_decode(vae, latent, (8, 8), (2, 2))
    vae._localsr_stream_decode = True

    def fail(_):
        pytest.fail("The streamed path concatenated the tile before blending")

    vae.slicing_decode = fail
    actual = VideoAutoencoderKL.tiled_decode(vae, latent, (8, 8), (2, 2))
    torch.testing.assert_close(actual, expected, rtol=0, atol=0)
