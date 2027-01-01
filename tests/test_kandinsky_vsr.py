"""Kandinsky VSR 2.0 (Labs video upscaler): windows, plans, loading, attention and the worker.

The model tests use tiny random-weight versions of the release's Diffusers classes on the
CPU; the real bundle runs through scripts/bench_kandinsky_vsr.py.
"""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace

import av
import numpy as np
import pytest
import torch

from localsr.core import video_engines
from localsr.core.model_catalog import VIDEO_CATALOG_BY_ID
from localsr.core.video_engines import TemporalEngineUnavailable, resolve_video_engine
from localsr.core.video_io import probe_video
from localsr.video_models.kandinsky_vsr import engine as kvsr_engine
from localsr.video_models.kandinsky_vsr import pipeline as kp
from localsr.video_models.kandinsky_vsr import plans
from localsr.video_models.kandinsky_vsr.engine import (
    KandinskyVSREngine,
    output_size,
    resolution_scale_for,
)
from localsr.video_models.kandinsky_vsr.windows import (
    blend_windows,
    crossfade_context,
    model_frame_count,
    plan_windows,
)
from localsr.worker.server import WorkerServer, _engine_features, _video_engines

ROOT = Path(__file__).resolve().parents[1]
GIB = 2**30
TINY_TILES = ((256, 256), (256, 384), (384, 256))


# ----- tiny models -----------------------------------------------------------------------------


def _tiny_parts(seed: int = 0):
    from diffusers.models.autoencoders.autoencoder_kandinsky6_sr import Kandinsky6SRVAE
    from diffusers.models.latent_upscaler.latent_upscaler_kandinsky6_sr import (
        Kandinsky6SRLatentUpscalerBank,
    )
    from diffusers.models.transformers.transformer_kandinsky6_sr import (
        Kandinsky6SRTransformer3DModel,
    )

    torch.manual_seed(seed)
    transformer = Kandinsky6SRTransformer3DModel(
        in_visual_dim=4,
        out_visual_dim=40,
        time_dim=32,
        model_dim=64,
        ff_dim=128,
        num_visual_blocks=2,
        axes_dims=(8, 12, 12),
        tile_sizes=TINY_TILES,
    ).eval()
    vae = Kandinsky6SRVAE(
        latent_channels=4,
        encoder_block_out_channels=(4, 8, 8, 8, 8),
        decoder_block_out_channels=(4, 8, 8, 8, 8),
        layers_per_block=1,
    ).eval()
    bank = Kandinsky6SRLatentUpscalerBank(
        in_channels=4,
        stage_channels=(16, 8, 8),
        num_pre_blocks=1,
        num_mid_blocks=1,
        num_post_blocks=1,
        num_x2_adapter_blocks=1,
    ).eval()
    return transformer, vae, bank


def _tiny_models(seed: int = 0) -> tuple[kp.KVSRModels, object]:
    transformer, vae, bank = _tiny_parts(seed)
    models = kp.KVSRModels(
        transformer=transformer, vae=vae, device=torch.device("cpu"), dtype=torch.float32
    )
    models.upscalers = {2: bank._models[0], 4: bank._models[1]}
    return models, bank


def _tiny_engine(plan: plans.KVSRPlan | None = None) -> KandinskyVSREngine:
    models, _ = _tiny_models()
    plan = plan or plans.KVSRPlan("test", window=9, overlap=4, vae_segment=4, attention_chunk=128)
    return KandinskyVSREngine.from_models(models, plan)


def _frames(count: int, width: int = 160, height: int = 96, seed: int = 0) -> list[np.ndarray]:
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 256, size=(height, width + count, 3), dtype=np.uint8)
    return [np.ascontiguousarray(base[:, index : index + width]) for index in range(count)]


# ----- windows ---------------------------------------------------------------------------------


@pytest.mark.parametrize(("frames", "expected"), [(1, 1), (2, 5), (5, 5), (17, 17), (18, 21)])
def test_model_frame_count_is_the_next_one_plus_four_k(frames, expected):
    assert model_frame_count(frames) == expected


def test_a_clip_shorter_than_a_window_is_one_padded_window():
    (window,) = plan_windows(20, 33, 8)
    assert (window.start, window.frames, window.padded) == (0, 20, 21)
    assert np.all(window.weights == 1.0)
    (exact,) = plan_windows(17, 33, 8)
    assert (exact.frames, exact.padded) == (17, 17)


@pytest.mark.parametrize("n_frames", [34, 58, 59, 70, 101, 200])
def test_windows_cover_every_frame_and_their_weights_sum_to_one(n_frames):
    windows = plan_windows(n_frames, 33, 8)
    coverage = np.zeros(n_frames)
    weight = np.zeros(n_frames)
    for window in windows:
        assert window.frames <= window.padded <= 33
        assert (window.padded - 1) % 4 == 0
        coverage[window.start : window.stop] += 1
        weight[window.start : window.stop] += window.weights
    assert np.all((coverage >= 1) & (coverage <= 2))
    # The first window starts the clip at full weight and the last one ends it at full weight.
    assert windows[0].start == 0 and windows[0].weights[0] == 1.0
    assert windows[-1].stop == n_frames and windows[-1].weights[-1] == 1.0
    np.testing.assert_allclose(weight, 1.0, atol=1e-6)


def test_regular_windows_step_by_window_minus_overlap():
    windows = plan_windows(58, 33, 8)
    assert [w.start for w in windows] == [0, 25]
    first, second = windows
    ramp = (np.arange(8) + 0.5) / 8
    np.testing.assert_allclose(second.weights[:8], ramp)
    np.testing.assert_allclose(first.weights[25:], 1 - ramp)


@pytest.mark.parametrize(("window", "overlap"), [(32, 8), (33, 17), (33, -1), (10, 2), (0, 0)])
def test_windows_refuse_lengths_the_model_cannot_take(window, overlap):
    with pytest.raises(ValueError):
        plan_windows(100, window, overlap)


def test_blend_crossfades_the_overlap_and_passes_the_rest_through():
    windows = plan_windows(58, 33, 8)
    values = {0: 40, 25: 200}

    def run(window):
        return [np.full((2, 2, 3), values[window.start], np.uint8)] * window.frames

    blended = list(blend_windows(58, windows, run))
    assert len(blended) == 58
    assert all(int(frame[0, 0, 0]) == 40 for frame in blended[:25])
    assert all(int(frame[0, 0, 0]) == 200 for frame in blended[33:])
    ramp = (np.arange(8) + 0.5) / 8
    expected = np.rint(40 * (1 - ramp) + 200 * ramp)
    assert [int(frame[0, 0, 0]) for frame in blended[25:33]] == expected.astype(int).tolist()


def test_blend_of_identical_windows_is_exact_with_a_short_last_window():
    frames = _frames(59, 8, 8)
    windows = plan_windows(59, 33, 8)
    assert [w.start for w in windows] == [0, 25, 50]
    assert (windows[-1].frames, windows[-1].padded) == (9, 9)
    blended = list(blend_windows(59, windows, lambda w: frames[w.start : w.stop]))
    for got, want in zip(blended, frames, strict=True):
        np.testing.assert_array_equal(got, want)


def test_crossfade_context_moves_from_the_old_to_the_new_output():
    old = [np.full((1, 1, 3), 0, np.uint8)] * 4
    new = [np.full((1, 1, 3), 255, np.uint8)] * 4
    mixed = [int(f[0, 0, 0]) for f in crossfade_context(old, new)]
    assert mixed == [32, 96, 159, 223]


# ----- settings: size, scale and frame rate ------------------------------------------------------


@pytest.mark.parametrize(
    ("short", "target", "scale"),
    [(180, 360, 2), (480, 720, 2), (480, 1080, 2.25), (180, 405, 2.25), (180, 540, 4),
     (180, 720, 4), (480, 1000, 2.25), (180, 1080, 4)],
)  # fmt: skip
def test_size_choices_map_to_the_smallest_model_scale_that_reaches_them(short, target, scale):
    width = round(short * 16 / 9)
    out_w, out_h = output_size(width, short, target)
    assert resolution_scale_for(width, short, out_w, out_h) == scale


def test_output_size_keeps_proportions_like_the_other_temporal_engines():
    from localsr.video_models.flashvsr.engine import output_size as flash_size

    for width, height, target in [(320, 180, 360), (720, 480, 1080), (853, 480, 1440)]:
        assert output_size(width, height, target) == flash_size(width, height, target)
    assert output_size(320, 180, 0) == (640, 360)


def test_a_smaller_output_than_the_source_shrinks_the_frames_first():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    assert KandinskyVSREngine.prepare_frame(frame, 720).shape == (360, 640, 3)
    small = np.zeros((180, 320, 3), np.uint8)
    assert KandinskyVSREngine.prepare_frame(small, 360) is small


# ----- the model run ---------------------------------------------------------------------------


def test_the_window_run_matches_diffusers_pipeline_with_the_same_noise():
    from diffusers.pipelines.kandinsky6.pipeline_kandinsky6_sr import Kandinsky6SRPipeline
    from diffusers.schedulers.scheduling_piflow import PiflowScheduler
    from diffusers.utils.torch_utils import randn_tensor

    models, bank = _tiny_models()
    frames = np.stack(_frames(9, 224, 160))
    reference_pipe = Kandinsky6SRPipeline(
        transformer=models.transformer,
        vae=models.vae,
        scheduler=PiflowScheduler(**kp.SCHEDULER_CONFIG),
        latent_upscaler=bank,
    )
    for scale in (2, 4):
        reference = reference_pipe(
            video=frames.astype(np.float32) / 255.0,
            resolution_scale=scale,
            num_inference_steps=2,
            generator=torch.Generator().manual_seed(0),
            output_type="np",
        ).frames[0]
        reference = (reference * 255).round().astype(np.uint8)
        kp.use_sdpa_attention(models.transformer, 128)
        generator = torch.Generator().manual_seed(0)
        out = kp.run_window(
            models,
            frames,
            scale,
            padded_frames=9,
            noise=lambda _i, shape, device, dtype, g=generator: randn_tensor(
                shape, generator=g, device=device, dtype=dtype
            ),
        )
        assert out.shape == reference.shape
        difference = np.abs(out.astype(int) - reference.astype(int))
        assert difference.max() <= 1 and difference.mean() < 1e-3
        # Restore Diffusers' processor for the next reference pass.
        from diffusers.models.transformers.transformer_kandinsky6_sr import (
            Kandinsky6SRAttention,
            Kandinsky6SRAttnProcessor,
        )

        for module in models.transformer.modules():
            if isinstance(module, Kandinsky6SRAttention):
                module.set_processor(Kandinsky6SRAttnProcessor())


def test_the_steps_are_forced_to_the_distilled_two():
    models, _ = _tiny_models()
    calls = []
    original = models.transformer.forward
    models.transformer.forward = lambda *a, **k: (calls.append(1), original(*a, **k))[1]
    timesteps = []
    original_set = models.scheduler.set_timesteps

    def record(steps, device=None, **kwargs):
        timesteps.append(steps)
        return original_set(steps, device=device, **kwargs)

    models.scheduler.set_timesteps = record
    kp.use_sdpa_attention(models.transformer, 128)
    frames = np.stack(_frames(5, 160, 96))
    kp.run_window(models, frames, 2, padded_frames=5, noise=kp.seeded_noise(1, 0))
    tiles = len(kp.plan_tile_grid(96, 160, 2, TINY_TILES).tiles)
    assert kp.NUM_INFERENCE_STEPS == 2
    assert timesteps == [2] * tiles
    assert len(calls) == 2 * tiles


def test_sdpa_attention_matches_dense_reference_for_diffusers_nabla_mask():
    from diffusers.models.transformers.transformer_kandinsky6_sr import (
        Kandinsky6SRAttention,
        Kandinsky6SRRoPE3D,
        _local_patch,
        apply_rotary,
        nabla_block_mask,
        sliding_tile_mask,
    )

    torch.manual_seed(3)
    attn = Kandinsky6SRAttention(64, 32).eval()
    shape = (3, 16, 24)  # a 256 x 384 tile of three latent frames
    tokens = torch.randn(1, *shape, 64)
    rope = Kandinsky6SRRoPE3D((8, 12, 12))(tuple(torch.arange(s) for s in shape), (1.0, 2.0, 2.0))
    group = (1, 8, 8)
    hidden = _local_patch(tokens, shape, group, dim=1).flatten(1, 2)
    rope = _local_patch(rope, shape, group, dim=0).flatten(0, 1)
    sta = sliding_tile_mask(3, 2, 3, (1, 1, 1), torch.device("cpu"))  # a sparse prior
    params = {"sta_mask": sta, "threshold": 0.8}
    with torch.no_grad():
        query = attn.query_norm(attn.to_query(hidden).unflatten(-1, (2, 32)))
        key = attn.key_norm(attn.to_key(hidden).unflatten(-1, (2, 32)))
        query = apply_rotary(query, rope).transpose(1, 2)
        key = apply_rotary(key, rope).transpose(1, 2)
        value = attn.to_value(hidden).unflatten(-1, (2, 32)).transpose(1, 2)
        # Eager flex consults mask_mod, while this BlockMask stores the NABLA pattern as
        # full-block indices for the compiled kernel. Expand those indices for the oracle.
        blocks = nabla_block_mask(query, key, sta, thr=0.8).to_dense().bool()
        assert blocks.any() and not blocks.all()
        allowed = blocks.repeat_interleave(64, dim=-2).repeat_interleave(64, dim=-1)
        scores = (query @ key.transpose(-1, -2)) / 32**0.5
        attention = scores.masked_fill(~allowed, -torch.inf).softmax(dim=-1) @ value
        reference = attn.out_layer(attention.transpose(1, 2).flatten(2, 3))
        for chunk in (64, 256, 4096):
            ours = kp.NablaSDPAttention(chunk)(attn, hidden, rope, params)
            torch.testing.assert_close(ours, reference, atol=2e-5, rtol=1e-4)


def test_nabla_mask_equals_diffusers_block_mask():
    from diffusers.models.transformers.transformer_kandinsky6_sr import nabla_block_mask

    torch.manual_seed(5)
    q, k = torch.randn(1, 2, 6 * 64, 32), torch.randn(1, 2, 6 * 64, 32)
    sta = torch.eye(6, dtype=torch.bool)
    dense = nabla_block_mask(q, k, sta, thr=0.8).to_dense().bool()
    assert torch.equal(kp.nabla_dense_mask(q, k, sta, 0.8), dense)


def test_the_decoder_norms_frame_by_frame_give_the_same_frames():
    models, _ = _tiny_models()
    torch.manual_seed(4)
    latents = torch.randn(1, 4, 5, 6, 8)
    with torch.no_grad():
        plain = kp.decode_latents(models.vae, latents, 4)
        with kp.lean_decoder(models.vae.decoder):
            lean = kp.decode_latents(models.vae, latents, 4)
        again = kp.decode_latents(models.vae, latents, 4)
    # Frame-by-frame norms sum in a different order: float32 rounding moves single values by ~1e-6
    # (14 Dec CI on macOS: 1.07e-6 at one of 626,688). A real error is orders of magnitude larger.
    torch.testing.assert_close(lean, plain, atol=1e-5, rtol=1e-5)
    torch.testing.assert_close(again, plain, atol=0, rtol=0)  # the patch is undone


@pytest.mark.parametrize("index", [0, 1])
def test_conv3d_as_conv2d_taps_gives_the_same_kvae_and_upscaler_output(index):
    models, bank = _tiny_models()
    torch.manual_seed(6)
    video = torch.rand(1, 3, 9, 64, 96) * 2 - 1
    before = {k: v.clone() for k, v in models.vae.state_dict().items()}
    apple = torch.device("mps")  # the switch only; the tensors stay on the CPU
    with torch.no_grad():
        latents = kp.encode_latents(models.vae, video, 4)
        decoded = kp.decode_latents(models.vae, latents, 4)
        upscaled = bank._models[index](latents)
        with kp.conv3d_by_taps(models.vae, apple), kp.conv3d_by_taps(bank, apple):
            taps_latents = kp.encode_latents(models.vae, video, 4)
            taps_decoded = kp.decode_latents(models.vae, latents, 4)
            taps_upscaled = bank._models[index](latents)
        # Elsewhere than on Apple GPUs nothing is patched.
        with kp.conv3d_by_taps(models.vae, torch.device("cpu")):
            assert not any(hasattr(m, "tap_weights") for m in models.vae.modules())
    torch.testing.assert_close(taps_latents, latents, atol=1e-5, rtol=1e-4)
    torch.testing.assert_close(taps_decoded, decoded, atol=1e-5, rtol=1e-4)
    torch.testing.assert_close(taps_upscaled, upscaled, atol=1e-5, rtol=1e-4)
    after = models.vae.state_dict()
    assert set(after) == set(before)
    for name, tensor in before.items():
        assert torch.equal(after[name], tensor), name


def test_kvae_segments_give_the_single_pass_result():
    models, _ = _tiny_models()
    video = torch.rand(1, 3, 17, 64, 64) * 2 - 1
    with torch.no_grad():
        whole = kp.encode_latents(models.vae, video, 16)
        for segment in (4, 8):
            torch.testing.assert_close(kp.encode_latents(models.vae, video, segment), whole)
        decoded = kp.decode_latents(models.vae, whole, 16)
        for segment in (4, 8):
            torch.testing.assert_close(kp.decode_latents(models.vae, whole, segment), decoded)
    with pytest.raises(ValueError):
        kp.encode_latents(models.vae, video, 6)


def test_small_frames_are_padded_to_the_tile_and_cropped_back():
    grid = kp.plan_tile_grid(180, 320, 2, ((512, 512), (512, 768), (768, 512)))
    assert (grid.base_height, grid.base_width) == (512, 768)
    assert (grid.padded_height, grid.padded_width) == (256, 384)
    assert grid.tiles == [(0, 0)]
    models, _ = _tiny_models()
    kp.use_sdpa_attention(models.transformer, 128)
    out = kp.run_window(
        models, np.stack(_frames(5, 100, 60)), 2, padded_frames=5, noise=kp.seeded_noise(0, 0)
    )
    assert out.shape == (5, 120, 200, 3)


# ----- the latent upscaler halves ----------------------------------------------------------------


@pytest.mark.parametrize("scale", [2, 4])
def test_only_the_jobs_half_of_the_upscaler_bank_is_read(tmp_path, monkeypatch, scale):
    from safetensors.torch import save_file

    _, _, bank = _tiny_parts()
    path = tmp_path / "bank.safetensors"
    save_file({k: v.contiguous() for k, v in bank.state_dict().items()}, str(path))

    from diffusers.models.latent_upscaler import latent_upscaler_kandinsky6_sr as module

    original = module.Kandinsky6SRLatentUpscaler

    def tiny(**kwargs):
        kwargs.update(
            in_channels=4, stage_channels=(16, 8, 8), num_pre_blocks=1, num_mid_blocks=1,
            num_post_blocks=1, num_x2_adapter_blocks=1,
        )  # fmt: skip
        return original(**kwargs)

    monkeypatch.setattr(module, "Kandinsky6SRLatentUpscaler", tiny)
    read: list[str] = []
    import safetensors

    real_open = safetensors.safe_open

    class Spy:
        def __init__(self, *args, **kwargs):
            self.handle = real_open(*args, **kwargs)

        def __enter__(self):
            self.inner = self.handle.__enter__()
            return self

        def __exit__(self, *exc):
            return self.handle.__exit__(*exc)

        def keys(self):
            return self.inner.keys()

        def get_tensor(self, name):
            read.append(name)
            return self.inner.get_tensor(name)

    monkeypatch.setattr(safetensors, "safe_open", Spy)
    half = kp.load_latent_upscaler(path, scale, torch.device("cpu"), torch.float32)
    index = kp.UPSCALER_INDEX[scale]
    parts = {
        2: ("mid_input_proj", "x2_branch"),
        4: (
            "input_proj",
            "pre_blocks",
            "upsample_1",
            "mid_blocks",
            "upsample_2",
            "post_blocks",
            "output_proj",
        ),
    }
    prefixes = tuple(f"_models.{index}.{part}." for part in parts[scale])
    assert read and all(name.startswith(prefixes) for name in read)
    assert set(read) == {name for name in bank.state_dict() if name.startswith(prefixes)}
    latents = torch.randn(1, 4, 3, 4, 6)
    with torch.no_grad():
        torch.testing.assert_close(half(latents), bank(latents, scale=scale, return_dict=False)[0])


def test_the_engine_loads_the_other_half_only_when_the_scale_changes(monkeypatch):
    models, _ = _tiny_models()
    models.upscalers = {}
    models.upscaler_path = Path("bank.safetensors")
    loaded = []
    monkeypatch.setattr(
        kp, "load_latent_upscaler", lambda _p, scale, *_a, **_k: loaded.append(scale) or scale
    )
    assert models.upscaler(2) == 2 and models.upscaler(2) == 2
    assert models.upscaler(4) == 4
    assert loaded == [2, 4] and list(models.upscalers) == [4]


# ----- memory plans ------------------------------------------------------------------------------


def test_plans_step_down_the_ladder_as_free_memory_shrinks():
    for kind in ("cuda", "mps"):
        ladder = plans.LADDERS[kind]
        if kind == "cuda":
            primary = tuple(p for p in ladder if p.window == plans.RESIDENT.window)
            fallbacks = tuple(p for p in ladder if p.window < plans.RESIDENT.window)
            for group in (primary, fallbacks):
                needs = [plans.plan_need_bytes(plan, kind, 2) for plan in group]
                assert needs == sorted(needs, reverse=True)
            for plan in primary:
                need = plans.plan_need_bytes(plan, kind, 2)
                assert plans.choose_plan(need, kind, 2) == (plan, need)
            smallest = min(plans.plan_need_bytes(plan, kind, 2) for plan in ladder)
            assert plans.choose_plan(smallest - 1, kind, 2) == (None, smallest)
        else:
            needs = [plans.plan_need_bytes(plan, kind, 2) for plan in ladder]
            assert needs == sorted(needs, reverse=True)
            for plan, need in zip(ladder, needs, strict=True):
                assert plans.choose_plan(need, kind, 2) == (plan, need)
            assert plans.choose_plan(needs[-1] - 1, kind, 2) == (None, needs[-1])
    # A 4x job holds the larger upscaler half.
    assert plans.plan_need_bytes(plans.RESIDENT, "cuda", 4) > plans.plan_need_bytes(
        plans.RESIDENT, "cuda", 2
    )
    # Every window holds 1 + 4k frames and at most half a window of overlap.
    for plan in {p for ladder in plans.LADDERS.values() for p in ladder}:
        assert (plan.window - 1) % 4 == 0 and 2 * plan.overlap <= plan.window - 1
        assert plan.vae_segment % 4 == 0 and plan.attention_chunk % 64 == 0
    assert not any(plan.offload for plan in plans.LADDERS["mps"])


def test_a_16_gb_graphics_card_gets_a_plan_and_an_apple_gpu_too():
    assert plans.choose_plan(int(14.5 * GIB), "cuda", 2)[0] is not None
    assert plans.choose_plan(int(14.5 * GIB), "cuda", 4)[0] is not None
    # A 16 GB Mac with 7 GB to spare (the measured budget of the shared test Mac) runs 2x
    # stage by stage; its whole bundle at once would not fit.
    plan, need = plans.choose_plan(7 * 10**9, "mps", 2)
    assert plan is not None and plan.staged and need <= 7 * 10**9
    assert plans.plan_need_bytes(plans.RESIDENT, "mps", 2) > 7 * 10**9


def _fake_gpu(monkeypatch, kind: str) -> None:
    """Let the engine believe it has a ``kind`` GPU while its tensors stay on the CPU."""
    monkeypatch.setattr(kvsr_engine, "resolve_device", lambda _d: torch.device(kind))
    monkeypatch.setattr(kvsr_engine, "compute_dtype", lambda *_a: torch.float32)
    monkeypatch.setattr(kvsr_engine, "host_free_memory", lambda: 32 * GIB)
    if kind == "mps":
        monkeypatch.setattr(plans, "mac_total_memory", lambda: 16 * GIB)


def test_mac_uses_staged_weights_even_when_metal_reports_extra_memory(monkeypatch):
    _fake_gpu(monkeypatch, "mps")
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _: (14 * GIB, "measured"))
    monkeypatch.setattr(KandinskyVSREngine, "_attach", lambda self, models, plan: None)
    plans_seen = []
    monkeypatch.setattr(KandinskyVSREngine, "_load", lambda self, plan: plans_seen.append(plan))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    KandinskyVSREngine("", "mps", files=files)
    assert plans_seen[0].staged
    with pytest.raises(TemporalEngineUnavailable, match="at most 17 frames"):
        KandinskyVSREngine("", "mps", files=files, plan=replace(plans.MAC_STAGED, window=33))
    assert len(plans_seen) == 1


def test_mac_refuses_native_4x_before_any_stage_reads_weights(monkeypatch):
    _fake_gpu(monkeypatch, "mps")
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _: (14 * GIB, "measured"))
    monkeypatch.setattr(KandinskyVSREngine, "_cap_mps", lambda self, scale: None)
    monkeypatch.setattr(kvsr_engine, "run_windows", lambda *a, **kw: pytest.fail("started stages"))
    engine = KandinskyVSREngine(
        "", "mps", files={role: Path(role) for role in kvsr_engine.ROLES}, plan=plans.MAC_STAGED
    )
    with pytest.raises(TemporalEngineUnavailable, match="4x.*Apple"):
        engine.process_frames(_frames(5, 64, 48), resolution=192)


@pytest.fixture
def mac_admission_engine(monkeypatch):
    """Use the worker's staged engine and real admission, without GPU stages or output resizing."""
    _fake_gpu(monkeypatch, "mps")
    monkeypatch.setattr(kvsr_engine, "compute_dtype", lambda *_a: torch.bfloat16)
    measured = {"free": 48 * GIB}
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (measured["free"], "measured"))
    monkeypatch.setattr(
        KandinskyVSREngine,
        "_load",
        lambda self, plan: SimpleNamespace(
            device=self.device,
            dtype=self.dtype,
            transformer=None,
            vae=None,
            upscalers={},
            tile_sizes=((512, 512), (512, 768), (768, 512)),
            release=lambda: None,
        ),
    )
    caps = []
    monkeypatch.setattr(
        KandinskyVSREngine, "_cap_mps", lambda self, free, extra: caps.append((free, extra))
    )
    monkeypatch.setattr(kvsr_engine, "_to_output", lambda frame, _w, _h: frame)

    def run_windows(models, clips, scale, **kwargs):
        for index, clip in enumerate(clips):
            kwargs["consume"](index, np.zeros((len(clip), 1, 1, 3), np.uint8))

    monkeypatch.setattr(kvsr_engine, "run_windows", run_windows)
    engine = KandinskyVSREngine("", "mps", files={role: Path(role) for role in kvsr_engine.ROLES})
    assert engine.plan is plans.MAC_STAGED
    return engine, measured, caps


@pytest.mark.parametrize("free_gib", [12, 48])
@pytest.mark.parametrize(
    ("width", "height", "resolution", "expected"),
    [
        (640, 360, 720, plans.MAC_STAGED),
        (1280, 720, 1440, plans.MAC_SHORT),
        (1280, 720, 1080, plans.MAC_SHORT),
        (1024, 576, 1152, plans.MAC_SHORT),
    ],
)
def test_mac_admission_counts_each_plans_own_host_buffers(
    mac_admission_engine, free_gib, width, height, resolution, expected
):
    engine, measured, caps = mac_admission_engine
    measured["free"] = free_gib * GIB
    frame = engine.prepare_frame(np.zeros((height, width, 3), np.uint8), resolution)
    result = engine.process_frames([frame] * 33, resolution=resolution)
    assert engine.plan is expected
    assert len(result) == 33
    [(available, host_extra)] = caps
    assert available + host_extra == plans.MAC_BUDGET_BYTES
    assert available >= plans.plan_need_bytes(expected, "mps", 2)


@pytest.mark.parametrize("resolution", [1080, 2160])
def test_mac_admission_reports_the_fixed_budget_for_1080p_sources(
    mac_admission_engine, monkeypatch, resolution
):
    engine, _, caps = mac_admission_engine
    monkeypatch.setattr(kvsr_engine, "run_windows", lambda *a, **kw: pytest.fail("started stages"))
    frame = engine.prepare_frame(np.zeros((1080, 1920, 3), np.uint8), resolution)
    with pytest.raises(TemporalEngineUnavailable, match="fixed 7 GB .*memory budget") as error:
        engine.process_frames([frame] * 33, resolution=resolution)
    assert "Choose a smaller output size. Use Per frame." in str(error.value)
    assert "Close other programs" not in str(error.value)
    assert caps == []


def test_mac_admission_reports_measured_memory_when_the_job_fits_the_fixed_budget(
    mac_admission_engine, monkeypatch
):
    engine, measured, caps = mac_admission_engine
    measured["free"] = 6_700_000_000
    monkeypatch.setattr(kvsr_engine, "run_windows", lambda *a, **kw: pytest.fail("started stages"))
    frame = np.zeros((720, 1280, 3), np.uint8)
    with pytest.raises(TemporalEngineUnavailable, match=r"is free \(measured\)") as error:
        engine.process_frames([frame] * 33, resolution=1440)
    assert "Close other programs" in str(error.value)
    assert caps == []


def test_24gb_mac_admits_1080p_to_4k_and_720p_to_1440p_and_steps_down_when_busy(
    mac_admission_engine, monkeypatch
):
    engine, measured, caps = mac_admission_engine
    monkeypatch.setattr(plans, "mac_total_memory", lambda: 24 * GIB)
    budget_24 = plans.mac_budget_bytes(24 * GIB)
    assert budget_24 == 10_500_000_000

    measured["free"] = 18 * GIB
    out_1440 = engine.process_frames([np.zeros((720, 1280, 3), np.uint8)] * 33, resolution=1440)
    assert engine.plan is plans.MAC_STAGED
    assert len(out_1440) == 33
    assert caps[-1][0] + caps[-1][1] == budget_24

    out_4k = engine.process_frames([np.zeros((1080, 1920, 3), np.uint8)] * 33, resolution=2160)
    assert engine.plan is plans.MAC_STAGED
    assert len(out_4k) == 33

    # Under heavier memory pressure (8 GiB free), 1080p -> 4K steps down cleanly to MAC_SHORT.
    measured["free"] = 8 * GIB
    out_4k_short = engine.process_frames(
        [np.zeros((1080, 1920, 3), np.uint8)] * 33, resolution=2160
    )
    assert engine.plan is plans.MAC_SHORT
    assert len(out_4k_short) == 33

    # Below MAC_SHORT's need, refusal names the live free memory rather than the 16 GB 7 GB cap.
    caps.clear()
    measured["free"] = 7 * GIB
    monkeypatch.setattr(kvsr_engine, "run_windows", lambda *a, **kw: pytest.fail("started stages"))
    with pytest.raises(TemporalEngineUnavailable, match=r"7\.0 GB is free \(measured\)") as error:
        engine.process_frames([np.zeros((1080, 1920, 3), np.uint8)] * 33, resolution=2160)
    assert "fixed 7 GB" not in str(error.value)
    assert "Close other programs" in str(error.value)
    assert caps == []

    # An oversized 8K target that exceeds the 24 GB Mac's budget reports the 10.5 GB budget.
    measured["free"] = 20 * GIB
    with pytest.raises(TemporalEngineUnavailable, match=r"fixed 10\.5 GB Apple GPU memory budget"):
        engine.process_frames([np.zeros((2160, 3840, 3), np.uint8)] * 33, resolution=4320)


def test_cap_mps_preserves_stage_headroom_for_normal_worker_rss(monkeypatch):
    import localsr.worker.edit_guard as edit_guard

    _fake_gpu(monkeypatch, "mps")
    fractions: list[float] = []
    state = {
        "total": 16 * GIB,
        "recommended": 11 * GIB,
        "driver": 0,
        "rss": int(1.35 * GIB),
    }
    monkeypatch.setattr(plans, "mac_total_memory", lambda: state["total"])
    monkeypatch.setattr(edit_guard, "process_memory", lambda _p: state["rss"])
    monkeypatch.setattr(
        torch.mps, "driver_allocated_memory", lambda: state["driver"], raising=False
    )
    monkeypatch.setattr(
        torch.mps, "recommended_max_memory", lambda: state["recommended"], raising=False
    )
    monkeypatch.setattr(
        torch.mps,
        "set_per_process_memory_fraction",
        lambda frac: fractions.append(frac),
        raising=False,
    )
    monkeypatch.setattr(
        KandinskyVSREngine,
        "_load",
        lambda self, plan: SimpleNamespace(
            device=self.device,
            dtype=self.dtype,
            transformer=None,
            vae=None,
            upscalers={},
            tile_sizes=((512, 512), (512, 768), (768, 512)),
            release=lambda: None,
        ),
    )
    monkeypatch.setattr(kvsr_engine, "_to_output", lambda frame, _w, _h: frame)
    monkeypatch.setattr(
        kvsr_engine,
        "run_windows",
        lambda models, clips, scale, **kw: [
            kw["consume"](i, np.zeros((len(c), 1, 1, 3), np.uint8)) for i, c in enumerate(clips)
        ],
    )

    # 16 GB Mac running 720p -> 1440p: shorter 12-frame clip admits MAC_STAGED with cap >=
    # MAC_STAGED's Metal peak; 33-frame clip steps down to MAC_SHORT with cap >= MAC_SHORT's peak.
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (10 * GIB, "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    engine_16 = KandinskyVSREngine("", "mps", files=files)
    engine_16.process_frames([np.zeros((720, 1280, 3), np.uint8)] * 12, resolution=1440)
    assert engine_16.plan is plans.MAC_STAGED
    metal_need_staged_16 = plans.plan_need_bytes(plans.MAC_STAGED, "mps", 2) - plans.MAC_HOST_BYTES
    assert fractions[-1] * state["recommended"] >= metal_need_staged_16

    engine_16.process_frames([np.zeros((720, 1280, 3), np.uint8)] * 33, resolution=1440)
    assert engine_16.plan is plans.MAC_SHORT
    metal_need_short = plans.plan_need_bytes(plans.MAC_SHORT, "mps", 2) - plans.MAC_HOST_BYTES
    assert fractions[-1] * state["recommended"] >= metal_need_short

    # Abnormal non-Metal worker bloat on a 16 GB Mac still refuses before running stages.
    state["rss"] = int(5.2 * GIB)
    with pytest.raises(TemporalEngineUnavailable, match="too little memory for its Apple GPU plan"):
        engine_16.process_frames([np.zeros((720, 1280, 3), np.uint8)] * 33, resolution=1440)

    # 24 GB Mac with 20 GiB wired limit running 1080p -> 4K (MAC_STAGED): full stage headroom.
    state.update({"total": 24 * GIB, "recommended": 20 * GIB, "rss": int(1.5 * GIB)})
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (18 * GIB, "measured"))
    engine_24 = KandinskyVSREngine("", "mps", files=files)
    engine_24.process_frames([np.zeros((1080, 1920, 3), np.uint8)] * 33, resolution=2160)
    assert engine_24.plan is plans.MAC_STAGED
    metal_need_staged = plans.plan_need_bytes(plans.MAC_STAGED, "mps", 2) - plans.MAC_HOST_BYTES
    assert fractions[-1] * state["recommended"] >= metal_need_staged


def test_worker_oom_after_plan_step_down_reports_active_window_size(tmp_path, monkeypatch):
    import localsr.worker.server as server_module

    source = tmp_path / "in.mp4"
    output = tmp_path / "out.mp4"
    _write_clip(source, _frames(21, 64, 48), 24)
    monkeypatch.setattr(server_module, "require_video_room", lambda *_a, **_k: None)
    monkeypatch.setattr(server_module, "send_message", lambda _m: None)

    class SteppingDownOOMEngine:
        blends_context = True
        temporal_window = 17
        max_temporal_window = 43
        max_temporal_overlap = 4
        log_callback = None

        def process_frames(self, frames, *, progress_callback=None, **kwargs):
            self.temporal_window = 9
            if progress_callback is not None:
                progress_callback("enhancing", 0, 1)
            raise TemporalEngineUnavailable(plans.oom_exhausted(plans.MAC_SHORT, "mps"))

        def close(self):
            pass

    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _: False,
    )
    with pytest.raises(RuntimeError, match="windows of 9 frames") as exc:
        WorkerServer._run_temporal_video_job(
            worker,
            "kvsr-window-sync",
            {
                "video_path": str(source),
                "output_video_path": str(output),
                "model_kind": "kandinsky_vsr",
                "device": "mps",
                "target_resolution": 96,
                "temporal_window": 33,
                "temporal_overlap": 8,
                "preview_enabled": False,
            },
            lambda *_a, **_k: SteppingDownOOMEngine(),
        )
    assert "windows of 17 frames" not in str(exc.value)


def test_no_plan_refuses_with_the_need_and_the_free_memory(monkeypatch):
    _fake_gpu(monkeypatch, "cuda")
    with pytest.raises(TemporalEngineUnavailable, match=r"needs about .* GB .* 1\.0 GB is free"):
        KandinskyVSREngine(
            "", "cuda", "bf16", files={role: Path(role) for role in kvsr_engine.ROLES},
            free_bytes=GIB,
        )  # fmt: skip


@pytest.mark.parametrize("kind", ["mps", "cuda"])
def test_a_plan_above_the_measured_free_memory_is_refused_not_attempted(monkeypatch, kind):
    _fake_gpu(monkeypatch, kind)
    loaded = []
    monkeypatch.setattr(kvsr_engine, "load_gguf_transformer", lambda *a, **k: loaded.append(a))
    monkeypatch.setattr(kvsr_engine, "load_vae", lambda *a, **k: loaded.append(a))
    measured = {"free": 0}
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (measured["free"], "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    for plan in plans.LADDERS[kind]:
        # Forced or chosen, a plan whose need is above the measured free memory never loads.
        measured["free"] = plans.plan_need_bytes(plan, kind, 2) - 1
        with pytest.raises(TemporalEngineUnavailable, match="needs about"):
            KandinskyVSREngine("", kind, files=files, plan=plan)
    smallest = min(plans.plan_need_bytes(plan, kind, 2) for plan in plans.LADDERS[kind])
    measured["free"] = smallest - 1
    with pytest.raises(TemporalEngineUnavailable, match="is free \\(measured\\)"):
        KandinskyVSREngine("", kind, files=files)
    assert loaded == []


def _staged_engine(monkeypatch, plan: plans.KVSRPlan, free: dict) -> tuple:
    """An engine on a staged plan whose stages read the tiny models, recording each read."""
    import copy

    _fake_gpu(monkeypatch, "cpu")
    transformer, vae, bank = _tiny_parts()
    reads: list[str] = []

    def read_vae(_path, device, dtype, *, parts, cancel_event=None, mapped=False):
        reads.append("+".join(parts))
        partial = copy.deepcopy(vae)
        for unused in set(kp.VAE_PARTS) - set(parts):
            partial.get_submodule(unused).to("meta")
        return partial

    def read_transformer(_path, device, dtype, *, cancel_event=None, mapped=False):
        reads.append("transformer")
        return copy.deepcopy(transformer)

    def read_upscaler(_path, scale, device, dtype, *, cancel_event=None, mapped=False):
        reads.append(f"upscaler x{scale}")
        return copy.deepcopy(bank._models[kp.UPSCALER_INDEX[scale]])

    monkeypatch.setattr(kp, "load_vae", read_vae)
    monkeypatch.setattr(kp, "load_gguf_transformer", read_transformer)
    monkeypatch.setattr(kp, "load_latent_upscaler", read_upscaler)
    monkeypatch.setattr(kp, "_empty_transformer", lambda: transformer)
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (free["bytes"], "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    engine = KandinskyVSREngine("", "cpu", files=files, plan=plan)
    return engine, reads


TINY_STAGED = plans.KVSRPlan(
    "tiny-staged", window=9, overlap=4, vae_segment=4, attention_chunk=128,
    staged=True, chunk_windows=3,
)  # fmt: skip


def test_a_staged_plan_reads_each_stage_once_per_call_and_lets_it_go(monkeypatch):
    free = {"bytes": 10**12}
    engine, reads = _staged_engine(monkeypatch, TINY_STAGED, free)
    assert reads == [] and engine.models.transformer is None
    assert engine.max_temporal_window == 9 + 2 * 5
    frames = _frames(19, 64, 48)
    staged = engine.process_frames(frames, resolution=96)
    # Three windows: every stage's weights are read once for all of them, in stage order.
    assert len(plan_windows(19, 9, 4)) == 3
    assert reads == ["encoder", "upscaler x2", "transformer", "decoder"]
    # The same windows with the models resident give the same frames.
    resident = KandinskyVSREngine.from_models(
        _tiny_models()[0],
        plans.KVSRPlan("tiny", window=9, overlap=4, vae_segment=4, attention_chunk=128),
    ).process_frames(frames, resolution=96)
    for got, want in zip(staged, resident, strict=True):
        np.testing.assert_array_equal(got, want)


def test_staged_weights_are_released_after_their_stage(monkeypatch):
    free = {"bytes": 10**12}
    engine, _ = _staged_engine(monkeypatch, TINY_STAGED, free)
    seen = {}
    for name in ("encoder_stage", "decoder_stage"):
        original = getattr(engine.models, name)

        def spy(original=original, name=name):
            stage = original()
            vae = stage.__enter__()
            seen[name] = vae
            return _Reenter(stage, vae)

        setattr(engine.models, name, spy)
    engine.process_frames(_frames(9, 64, 48), resolution=96)
    for vae in seen.values():
        assert all(t.device.type == "meta" for t in vae.parameters())


class _Reenter:
    def __init__(self, stage, value):
        self.stage, self.value = stage, value

    def __enter__(self):
        return self.value

    def __exit__(self, *exc):
        return self.stage.__exit__(*exc)


def test_every_call_is_admitted_again_and_steps_down_or_refuses(monkeypatch):
    small = plans.KVSRPlan(
        "tiny-small", window=5, overlap=2, vae_segment=4, attention_chunk=64,
        staged=True, chunk_windows=2,
    )  # fmt: skip
    monkeypatch.setitem(plans.LADDERS, "cuda", (TINY_STAGED, small))
    monkeypatch.setattr(kvsr_engine, "LADDERS", plans.LADDERS)
    big = plans.plan_need_bytes(TINY_STAGED, "cuda", 2)
    little = plans.plan_need_bytes(small, "cuda", 2)
    assert little < big
    free = {"bytes": big}
    engine, reads = _staged_engine(monkeypatch, TINY_STAGED, free)
    # Other programs took memory since the load: the next call steps down the ladder.
    free["bytes"] = little
    out = engine.process_frames(_frames(9, 64, 48), resolution=96)
    assert engine.plan is small and len(out) == 9
    # Less than the smallest plan needs: the call is refused before any stage reads weights.
    free["bytes"] = little - 1
    reads.clear()
    with pytest.raises(TemporalEngineUnavailable, match="needs about"):
        engine.process_frames(_frames(9, 64, 48), resolution=96)
    assert reads == []
    # A 4x job needs the larger upscaler half: admitted against its own need.
    free["bytes"] = plans.plan_need_bytes(small, "cuda", 4) - 1
    with pytest.raises(TemporalEngineUnavailable, match="for 4x"):
        engine.process_frames(_frames(5, 64, 48), resolution=192)
    assert reads == []


def test_decoder_pieces_cover_the_tile_and_blend_their_seams():
    models, _ = _tiny_models()
    torch.manual_seed(2)
    latents = torch.randn(1, 4, 3, 10, 14)
    with torch.no_grad():
        whole = kp.decode_latents(models.vae, latents, 4)
        # No pieces, or pieces as large as the tile: the plain decode.
        torch.testing.assert_close(kp.decode_tiled(models.vae, latents, 4, 0), whole)
        torch.testing.assert_close(kp.decode_tiled(models.vae, latents, 4, 14), whole)
        pieces = kp.decode_tiled(models.vae, latents, 4, 8)
    assert pieces.shape == whole.shape
    # Away from the seams each pixel is one piece's own decode; at the seams a blend.
    torch.testing.assert_close(pieces[..., :64, :64], whole[..., :64, :64], atol=0.15, rtol=0)
    assert (pieces - whole).abs().mean() < 0.05
    with pytest.raises(ValueError):
        kp.decode_tiled(models.vae, latents, 4, kp.DECODE_OVERLAP)


def test_decoder_blend_preserves_uniform_pixels_at_the_last_tile(monkeypatch):
    def decode_uniform(_vae, latents, _segment):
        h, w = latents.shape[-2:]
        return torch.full((1, 3, 1, h * kp.SPATIAL_FACTOR, w * kp.SPATIAL_FACTOR), 0.5)

    monkeypatch.setattr(kp, "decode_latents", decode_uniform)
    result = kp.decode_tiled(None, torch.zeros(1, 4, 1, 15, 15), 4, 8)
    torch.testing.assert_close(result, torch.full_like(result, 0.5))


# ----- refusals and the worker ------------------------------------------------------------------


@pytest.mark.parametrize("device", ["cpu", "directml:0", "xpu:0", "openvino:GPU"])
def test_devices_without_a_supported_gpu_backend_are_refused(device):
    with pytest.raises(TemporalEngineUnavailable, match="Kandinsky VSR 2.0"):
        KandinskyVSREngine("", device, "bf16")


def test_missing_bundle_files_are_named(tmp_path):
    with pytest.raises(FileNotFoundError, match="Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf"):
        kvsr_engine.bundle_paths(tmp_path, "kandinsky_vsr_2_q8")


def test_a_gguf_of_another_model_is_refused(tmp_path):
    import gguf

    path = tmp_path / "other.gguf"
    writer = gguf.GGUFWriter(str(path), "kandinsky-imagesr")
    writer.add_tensor("x", np.zeros(4, np.float32))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()
    with pytest.raises(ValueError, match="not a Kandinsky VSR GGUF file"):
        kp.load_gguf_transformer(path, torch.device("cpu"), torch.float32)


def test_no_global_module_hook_when_cancellation_is_absent(monkeypatch):
    models, _ = _tiny_models()
    if torch.backends.mps.is_available():
        models.device = torch.device("mps")
        for module in (models.vae, models.transformer, *models.upscalers.values()):
            module.to(models.device)
    plan = plans.KVSRPlan("test", window=9, overlap=4, vae_segment=4, attention_chunk=128)
    engine = KandinskyVSREngine.from_models(models, plan)

    def unexpected_registration(_hook):
        pytest.fail("An uncancellable job registered a global forward hook.")

    monkeypatch.setattr(
        torch.nn.modules.module, "register_module_forward_pre_hook", unexpected_registration
    )
    assert len(engine.process_frames(_frames(5, 64, 48), resolution=96)) == 5


def test_cancel_stops_inside_a_window():
    engine = _tiny_engine()
    cancel = threading.Event()
    seen = []

    def progress(stage, done, total):
        seen.append(stage)
        if stage == "enhancing":
            cancel.set()

    with pytest.raises(InterruptedError):
        engine.process_frames(
            _frames(9, 64, 48), resolution=96, cancel_event=cancel, progress_callback=progress
        )
    assert "decoding" not in seen


def test_the_engine_resolves_and_is_listed_when_its_runtime_is_present(monkeypatch):
    assert resolve_video_engine("kandinsky_vsr") is KandinskyVSREngine
    assert video_engines.kandinsky_vsr_runtime_issue() is None
    assert "kandinsky_vsr" in _video_engines()
    assert "video_kandinsky_vsr" in _engine_features(["spandrel_image", "kandinsky_vsr"])
    monkeypatch.setattr(video_engines, "kandinsky_vsr_runtime_issue", lambda: "no runtime")
    with pytest.raises(TemporalEngineUnavailable, match="no runtime"):
        resolve_video_engine("kandinsky_vsr")


def test_a_chunk_that_starts_with_the_last_frames_blends_them():
    engine = _tiny_engine()
    frames = _frames(13, 64, 48)
    first = engine.process_frames(frames[:9], resolution=96)
    again = engine.process_frames(frames[5:13], resolution=96, temporal_overlap=4)
    fresh = _tiny_engine().process_frames(frames[5:13], resolution=96)
    blended = crossfade_context(first[5:9], fresh[:4])
    for got, want in zip(again[:4], blended, strict=True):
        np.testing.assert_array_equal(got, want)
    for got, want in zip(again[4:], fresh[4:], strict=True):
        np.testing.assert_array_equal(got, want)


def _write_clip(path: Path, frames: list[np.ndarray], fps: int) -> None:
    height, width = frames[0].shape[:2]
    with av.open(str(path), "w") as container:
        stream = container.add_stream("libvpx-vp9", rate=fps)
        stream.width, stream.height, stream.pix_fmt = width, height, "yuv420p"
        stream.codec_context.time_base = Fraction(1, fps)
        stream.options = {"lossless": "1", "lag-in-frames": "0"}
        for index, rgb in enumerate(frames):
            frame = av.VideoFrame.from_ndarray(rgb, format="rgb24")
            frame.pts, frame.time_base = index, Fraction(1, fps)
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)


@pytest.mark.parametrize(
    "fps, keep", [(24, False), (25, False), (30, False), (60, False), (24, True)]
)
def test_worker_keeps_rate_and_frame_count_and_blends_every_seam(tmp_path, monkeypatch, fps, keep):
    import localsr.worker.server as server_module

    source = tmp_path / "in.mp4"
    output = tmp_path / "out.mp4"
    frames = _frames(21, 64, 48)
    _write_clip(source, frames, fps)
    monkeypatch.setattr(server_module, "require_video_room", lambda *_a, **_k: None)
    cancel_event = threading.Event()
    completed = []

    def send(message):
        if keep and isinstance(message, server_module.VideoFrameCompleted):
            cancel_event.set()
        if isinstance(message, server_module.VideoJobCompleted):
            completed.append(message)

    monkeypatch.setattr(server_module, "send_message", send)

    class Memory:
        latest = SimpleNamespace(clip_frames=9, output_width=0, output_height=0)

        def phase(self, _stage):
            pass

        def configure(self, width, height, clip_frames):
            self.latest.output_width, self.latest.output_height = width, height

        def sample(self):
            pass

    engine = _tiny_engine()
    calls = []
    process = engine.process_frames

    def spy(chunk, **kwargs):
        calls.append(len(chunk))
        return process(chunk, **kwargs)

    engine.process_frames = spy
    import localsr.core.video_io as video_io

    written: list[np.ndarray] = []
    real_encode = video_io.encode_video

    def capture(frames_iter, *args, **kwargs):
        def record():
            for frame in frames_iter:
                written.append(frame.rgb.copy())
                yield frame

        return real_encode(record(), *args, **kwargs)

    monkeypatch.setattr(video_io, "encode_video", capture)
    worker = SimpleNamespace(
        cancel_event=cancel_event,
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _: keep,
    )

    def factory(*_args, model_scale):
        assert model_scale == 2
        return engine

    WorkerServer._run_temporal_video_job_impl(
        worker,
        "kvsr-rate",
        {
            "video_path": str(source),
            "output_video_path": str(output),
            "model_kind": "kandinsky_vsr",
            "video_codec": "vp9",
            "container": "mp4",
            "target_resolution": 96,
            "temporal_window": 33,
            "temporal_overlap": 8,
            "preview_enabled": False,
        },
        factory,
        Memory(),
    )
    (done,) = completed
    probe = probe_video(done.output_path)
    assert (probe.width, probe.height) == (128, 96)
    assert probe.frame_count == (9 if keep else 21)
    assert abs(probe.fps - fps) < 0.01
    assert done.partial is keep
    if keep:
        assert done.kept_frames == 9
    # After the first 9 frames, a full chunk has 4 shared and 5 new frames.
    assert calls == ([9] if keep else [9, 9, 9, 6])
    # Each chunk's last 4 frames wait for the next chunk, which blends them: the written
    # frames are the replayed calls' outputs with every shared frame crossfaded.
    # The lossless VP9 encode preserves YUV samples. Replay from the decoded RGB samples
    # so the round trip through YUV420 is also identical to the worker's input.
    decoded = [frame.rgb for frame in video_io.decode_timed_frames(str(source))]
    replay = _tiny_engine()
    expected = []
    chunks = [(0, 9, 9)] if keep else [(0, 9, 5), (5, 14, 5), (10, 19, 5), (15, 21, 6)]
    for start, stop, take in chunks:
        expected += replay.process_frames(
            decoded[start:stop], resolution=96, temporal_overlap=4 if start else 0
        )[:take]
    for got, want in zip(written, expected, strict=True):
        np.testing.assert_array_equal(got, want)


# ----- 16 GB decode calibration and OOM step-down ------------------------------------------------


@pytest.mark.parametrize("free_gib", [14.5, 15.85])
@pytest.mark.parametrize(
    ("in_w", "in_h", "resolution", "scale"),
    [
        (320, 180, 360, 2),  # 640x360 x2
        (456, 256, 512, 2),  # 912x512 x2
        (228, 128, 512, 4),  # 912x512 x4
    ],
)
def test_16gb_discrete_plan_picker_counts_decode_for_640x360_and_912x512(
    monkeypatch, free_gib, in_w, in_h, resolution, scale
):
    """On a 16 GB discrete GPU, auto must count the KVAE decode (calibrated against the
    measured 5.06 GiB trained-tile request) and never pick a full-tile resident plan
    (resident, lean, short) whose decode exceeds the 16 GB budget."""
    budget = int(free_gib * GIB)
    # Full-tile resident plans all OOM on 16 GB in KVAE decode.
    for oom_plan in (plans.RESIDENT, plans.LEAN, plans.SHORT):
        assert plans.plan_need_bytes(oom_plan, "cuda", scale) > 16 * GIB
    chosen, need = plans.choose_plan(budget, "cuda", scale)
    assert chosen is not None
    assert need <= budget
    assert chosen.name not in {"resident", "lean", "short"}
    assert chosen.decode_tile > 0 or chosen.staged

    # Also verify full engine admission (_admit) for the exact resolution and tile grid.
    _fake_gpu(monkeypatch, "cuda")
    monkeypatch.setattr(
        KandinskyVSREngine,
        "_load",
        lambda self, plan: SimpleNamespace(
            device=self.device,
            dtype=self.dtype,
            transformer=None,
            vae=None,
            upscalers={},
            tile_sizes=((512, 512), (512, 768), (768, 512)),
            release=lambda: None,
        ),
    )
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (budget, "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    engine = KandinskyVSREngine("", "cuda", files=files, model_scale=scale)
    out_w, out_h = output_size(in_w, in_h, resolution)
    assert resolution_scale_for(in_w, in_h, out_w, out_h) == scale
    grid = kp.plan_tile_grid(in_h, in_w, 4 if scale == 4 else 2, engine.models.tile_sizes)
    extra_px = grid.padded_height * grid.padded_width - grid.tile_height * grid.tile_width
    encode_extra = max(0, extra_px) * min(engine.plan.vae_segment + 1, 17) * 768
    engine._admit(scale, 0, encode_extra)
    assert engine.plan.name not in {"resident", "lean", "short"}
    total_need = plans.plan_need_bytes(engine.plan, "cuda", scale)
    if not engine.plan.staged:
        total_need += encode_extra
    assert total_need <= budget


def test_24gb_discrete_still_picks_resident_and_mps_unchanged():
    """Resident still fits on 24 GB+ discrete GPUs, and Apple/MPS plans stay unchanged."""
    assert plans.choose_plan(int(23.5 * GIB), "cuda", 2)[0] is plans.RESIDENT
    assert plans.choose_plan(int(24.0 * GIB), "cuda", 4)[0] is plans.RESIDENT
    # Unified memory (MPS) estimates stay calibrated to the 7 GB Mac budget.
    mps_plan, mps_need = plans.choose_plan(7 * 10**9, "mps", 2)
    assert mps_plan is plans.MAC_STAGED
    assert mps_need <= plans.MAC_BUDGET_BYTES
    assert plans.LADDERS["mps"] == (plans.MAC_STAGED, plans.MAC_SHORT)


def test_decode_oom_steps_down_once_keeps_done_frames_and_records_in_log_and_result(
    tmp_path, monkeypatch, caplog
):
    """A single OOM during KVAE decode frees cache, steps down once to the next smaller
    plan, keeps frames already completed, preserves output dimensions, and records the
    step-down in the engine, job log and worker VideoJobCompleted result."""
    import logging

    import localsr.worker.server as server_module

    large = plans.KVSRPlan(
        "tiny-large", window=9, overlap=4, vae_segment=4, attention_chunk=128,
        staged=True, decode_tile=0, chunk_windows=1,
    )  # fmt: skip
    smaller = plans.KVSRPlan(
        "tiny-smaller", window=9, overlap=4, vae_segment=4, attention_chunk=128,
        staged=True, decode_tile=8, chunk_windows=1,
    )  # fmt: skip
    monkeypatch.setitem(plans.LADDERS, "cuda", (large, smaller))
    monkeypatch.setattr(kvsr_engine, "LADDERS", plans.LADDERS)

    free = {"bytes": 10**12}
    engine, _reads = _staged_engine(monkeypatch, large, free)
    # Fail once on the second window's decode (after window 0 has already completed).
    real_decode = kp.decode_window
    decode_calls: list[tuple[int, int]] = []
    oom_raised = False

    def flaky_decode(vae, refined, window, device, segment, decode_tile, *, tick):
        nonlocal oom_raised
        decode_calls.append((len(decode_calls), decode_tile))
        if len(decode_calls) == 2 and not oom_raised:
            oom_raised = True
            raise torch.OutOfMemoryError("HIP out of memory. Tried to allocate 5.06 GiB")
        return real_decode(vae, refined, window, device, segment, decode_tile, tick=tick)

    monkeypatch.setattr(kp, "decode_window", flaky_decode)
    cache_releases = []
    real_release = kp.release_cached

    def spy_release(device):
        cache_releases.append(device)
        real_release(device)

    monkeypatch.setattr(kp, "release_cached", spy_release)
    monkeypatch.setattr(kvsr_engine, "release_cached", spy_release, raising=False)

    # Run through the worker to verify both job log (LogMessage) and result (VideoJobCompleted.notes).
    source = tmp_path / "in.mp4"
    output = tmp_path / "out.mp4"
    _write_clip(source, _frames(14, 64, 48), 24)
    monkeypatch.setattr(server_module, "require_video_room", lambda *_a, **_k: None)
    messages = []
    monkeypatch.setattr(server_module, "send_message", messages.append)

    class Memory:
        latest = SimpleNamespace(clip_frames=9, output_width=0, output_height=0)

        def phase(self, _stage):
            pass

        def configure(self, width, height, clip_frames):
            self.latest.output_width, self.latest.output_height = width, height

        def sample(self):
            pass

    worker = SimpleNamespace(
        cancel_event=threading.Event(),
        _emit_live_preview=lambda _: None,
        _keep_partial_for_job=lambda _: False,
    )
    with caplog.at_level(logging.WARNING, logger=kvsr_engine.__name__):
        WorkerServer._run_temporal_video_job_impl(
            worker,
            "kvsr-oom-stepdown",
            {
                "video_path": str(source),
                "output_video_path": str(output),
                "model_kind": "kandinsky_vsr",
                "video_codec": "vp9",
                "container": "mp4",
                "target_resolution": 96,
                "temporal_window": 14,
                "temporal_overlap": 4,
                "preview_enabled": False,
            },
            lambda *_a, **_k: engine,
            Memory(),
        )
    # 14 frames with window=9, overlap=4 is 2 windows: window 0 succeeded (dt=0), window 1
    # failed once (dt=0) and succeeded on retry (dt=8) without re-running window 0.
    assert [dt for _, dt in decode_calls] == [0, 0, 8]
    assert engine.plan is smaller
    assert len(engine.step_downs) == 1
    assert engine.step_downs[0]["from_plan"] == "tiny-large"
    assert engine.step_downs[0]["to_plan"] == "tiny-smaller"
    assert cache_releases
    probe = probe_video(str(output))
    assert (probe.width, probe.height) == (128, 96)
    assert probe.frame_count == 14
    completed = [m for m in messages if isinstance(m, server_module.VideoJobCompleted)]
    assert len(completed) == 1
    assert "tiny-large" in completed[0].notes and "tiny-smaller" in completed[0].notes
    log_msgs = [m.message for m in messages if isinstance(m, server_module.LogMessage)]
    assert any("tiny-large" in msg and "tiny-smaller" in msg for msg in log_msgs)
    assert any("tiny-large" in r.message and "tiny-smaller" in r.message for r in caplog.records)


def test_decode_oom_on_smallest_plan_stops_with_clear_error_and_no_retry_loop(monkeypatch):
    """An OOM on the smallest plan frees cache and stops immediately with a clear
    user-facing error, without retrying."""
    smallest = plans.KVSRPlan(
        "tiny-smallest", window=9, overlap=4, vae_segment=4, attention_chunk=128,
        staged=True, decode_tile=8, chunk_windows=1,
    )  # fmt: skip
    monkeypatch.setitem(plans.LADDERS, "cuda", (smallest,))
    monkeypatch.setattr(kvsr_engine, "LADDERS", plans.LADDERS)

    free = {"bytes": 10**12}
    engine, _reads = _staged_engine(monkeypatch, smallest, free)
    calls = 0

    def always_oom(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        raise torch.OutOfMemoryError("HIP out of memory. Tried to allocate 5.06 GiB")

    monkeypatch.setattr(kp, "decode_window", always_oom)
    with pytest.raises(
        TemporalEngineUnavailable, match=r"smallest.*plan|Kandinsky VSR 2\.0.*memory"
    ):
        engine.process_frames(_frames(9, 64, 48), resolution=96)
    assert calls == 1


def test_short_tiled_plan_is_in_cuda_ladder_as_host_ram_fallback_at_x2_and_x4():
    """The discrete ladder keeps short-tiled as a fallback when host RAM excludes stream
    plans, and prefers stream-8 at 14.5 GiB VRAM when host RAM fits."""
    cuda_ladder = plans.LADDERS["cuda"]
    assert plans.SHORT_TILED in cuda_ladder
    assert plans.SHORT_TILED.decode_tile > 0 and not plans.SHORT_TILED.staged
    assert cuda_ladder.index(plans.STREAM_3) < cuda_ladder.index(plans.SHORT_TILED)
    for scale in (2, 4):
        primary = [p for p in cuda_ladder if p.window == plans.RESIDENT.window]
        fallbacks = [p for p in cuda_ladder if p.window < plans.RESIDENT.window]
        for group in (primary, fallbacks):
            needs = [plans.plan_need_bytes(plan, "cuda", scale) for plan in group]
            assert needs == sorted(needs, reverse=True)
            assert len(set(needs)) == len(needs)
        picked, need = plans.choose_plan(int(14.5 * GIB), "cuda", scale)
        assert picked is plans.STREAM_8 and need <= int(14.5 * GIB)
        fallback, fb_need = plans.choose_plan(
            int(14.5 * GIB), "cuda", scale, host_free_bytes=int(1.5 * GIB)
        )
        assert fallback is plans.SHORT_TILED and fb_need <= int(14.5 * GIB)
    assert plans.OFFLOAD in plans.NAMED_PLANS["cuda"]
    assert plans.OFFLOAD not in cuda_ladder


def test_decode_oom_mid_batch_steps_down_to_smaller_window_and_keeps_completed_frames(monkeypatch):
    """When OOM hits on window 1 of a multi-window batch inside one process_frames call,
    stepping down to a plan with a smaller window keeps window 0's frames without re-running
    it and finishes with exact frame count and output size."""
    wide = plans.KVSRPlan(
        "tiny-wide", window=13, overlap=4, vae_segment=4, attention_chunk=128,
        staged=True, decode_tile=0, chunk_windows=2,
    )  # fmt: skip
    narrow = plans.KVSRPlan(
        "tiny-narrow", window=9, overlap=2, vae_segment=4, attention_chunk=128,
        staged=True, decode_tile=8, chunk_windows=2,
    )  # fmt: skip
    monkeypatch.setitem(plans.LADDERS, "cuda", (wide, narrow))
    monkeypatch.setattr(kvsr_engine, "LADDERS", plans.LADDERS)

    free = {"bytes": 10**12}
    engine, _reads = _staged_engine(monkeypatch, wide, free)
    real_decode = kp.decode_window
    seen: list[tuple[int, int]] = []
    tripped = False

    def fail_window_two(vae, refined, window, device, segment, decode_tile, *, tick):
        nonlocal tripped
        seen.append((window.count, decode_tile))
        if len(seen) == 2 and not tripped:
            tripped = True
            raise torch.OutOfMemoryError("CUDA out of memory. Tried to allocate 5.06 GiB")
        return real_decode(vae, refined, window, device, segment, decode_tile, tick=tick)

    monkeypatch.setattr(kp, "decode_window", fail_window_two)
    out = engine.process_frames(_frames(22, 64, 48), resolution=96)
    assert len(out) == 22
    assert all(frame.shape == (96, 128, 3) for frame in out)
    assert engine.plan is narrow
    assert len(engine.step_downs) == 1
    # Window 0 (13 frames, dt=0) succeeded once and was never re-run; window 1 (13 frames, dt=0)
    # failed once; the remaining 11 frames ran under narrow (window=9, overlap=2 -> 9 and 4).
    assert seen == [(13, 0), (13, 0), (9, 8), (4, 8)]


def test_staged_host_ram_cache_reuses_weights_when_budget_allows_and_drops_under_cap(monkeypatch):
    """On discrete staged plans, weights stay cached in host RAM between chunks when the
    available host RAM budget allows, avoiding disk re-reads; under a tight RAM cap (or on
    Apple unified memory) weights are released to meta after each stage."""
    plan = plans.KVSRPlan(
        "tiny-cache", window=9, overlap=4, vae_segment=4, attention_chunk=128,
        staged=True, chunk_windows=1,
    )  # fmt: skip
    free = {"bytes": 10**12}

    # Case 1: plenty of host RAM -> chunk 1 reads from disk, chunk 2 hits host cache (0 disk reads).
    monkeypatch.setattr(kp, "_available_host_ram_bytes", lambda: 32 * GIB)
    engine, reads = _staged_engine(monkeypatch, plan, free)
    engine.models.host_cache = True
    frames = _frames(14, 64, 48)
    cached_out = engine.process_frames(frames, resolution=96)
    assert reads == ["encoder", "upscaler x2", "transformer", "decoder"]
    assert engine.models.stage_disk_bytes_read > 0
    assert engine.models.stage_host_cache_hits == 4

    # Output matches an uncached staged run bit-for-bit.
    plain_engine, plain_reads = _staged_engine(monkeypatch, plan, free)
    plain_out = plain_engine.process_frames(frames, resolution=96)
    assert len(plain_reads) == 8  # 4 stages x 2 chunks
    for got, want in zip(cached_out, plain_out, strict=True):
        np.testing.assert_array_equal(got, want)

    # Case 2: tight host RAM cap -> weights are NOT retained in host RAM.
    monkeypatch.setattr(kp, "_available_host_ram_bytes", lambda: 1 * GIB)
    tight_engine, tight_reads = _staged_engine(monkeypatch, plan, free)
    tight_engine.models.host_cache = True
    tight_engine.process_frames(frames, resolution=96)
    assert len(tight_reads) == 8
    assert tight_engine.models.stage_host_cache_hits == 0
    assert tight_engine.models._cached_stages == {}

    # Case 3: Apple MPS never enables host_cache (unified memory).
    _fake_gpu(monkeypatch, "mps")
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (14 * GIB, "measured"))
    mps_engine = KandinskyVSREngine(
        "", "mps", files={role: Path(role) for role in kvsr_engine.ROLES}, plan=plans.MAC_STAGED
    )
    assert mps_engine.models.host_cache is False


def test_q8_blocks_single_copy_matches_imagesr_unpacker():
    """The fast single-copy Q8_0 unpacker in Kandinsky VSR matches ImageSR's bit-for-bit."""
    from localsr.image_models.kandinsky_sr.engine import q8_blocks_to_tensors

    rng = np.random.default_rng(7)
    raw = rng.integers(0, 256, size=(16 * (64 // 32) * 34,), dtype=np.uint8)
    raw.setflags(write=False)
    ref_v, ref_s = q8_blocks_to_tensors(raw, 16, 64)
    got_v, got_s = kp._q8_blocks_to_tensors(raw, 16, 64)
    assert torch.equal(got_v, ref_v)
    assert torch.equal(got_s.view(torch.int16), ref_s.view(torch.int16))


# ----- catalog and licences ----------------------------------------------------------------------

REVISION = "5932d05392420b67c1dac144d74212c442f0079e"
FILES = {
    "transformer": (
        "Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf",
        1_517_321_824,
        "c89c35dfcf858cd72c494adad7561a456b1641681b628f7c85ebf1e9f180ea75",
    ),
    "vae": (
        "kandinsky_vsr_2_kvae_bf16.safetensors",
        3_477_800_286,
        "76460024619d6be1618bea3d676b0164f597106f0a518cae306f71b66433266e",
    ),
    "latent_upscaler": (
        "kandinsky_vsr_2_latent_upscalers.safetensors",
        7_308_101_968,
        "ee43faf02cda418cf368a9c391e27f90045b440d16088ad0c3d1a04b763dcd91",
    ),
}


def test_catalog_entry_is_a_pinned_labs_video_model():
    model = VIDEO_CATALOG_BY_ID["kandinsky_vsr_2_q8"]
    assert model.name == "Kandinsky VSR 2.0 — Labs"
    assert (model.author, model.license_name, model.engine_kind) == (
        "Kandinsky Lab",
        "MIT",
        "kandinsky_vsr",
    )
    assert {f.role: (f.filename, f.size_bytes, f.sha256) for f in model.files} == FILES
    for file in model.files:
        assert f"/resolve/{REVISION}/" in file.download_url
    assert model.temporal_window == 33 and model.temporal_overlap == 8
    assert model.min_unified_memory_gb == 16
    assert 1 <= model.quality_tier <= 4 and model.speed_tier == 0


def test_desktop_export_lists_the_model_beside_flashvsr_and_seedvr2():
    manifest = json.loads(
        (ROOT / "desktop/src-tauri/resources/model-catalog.json").read_text(encoding="utf-8")
    )
    entry = next(m for m in manifest["video_models"] if m["model_id"] == "kandinsky_vsr_2_q8")
    assert entry["engine_kind"] == "kandinsky_vsr"
    assert entry["engine_id"] == "localsr.video.kandinsky_vsr"
    assert {f["sha256"] for f in entry["files"]} == {sha for _, _, sha in FILES.values()}


def test_licence_notices_name_every_file_with_its_digest():
    licences = (ROOT / "docs/model-licenses.md").read_text(encoding="utf-8")
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "Kandinsky VSR 2.0" in licences and "Kandinsky VSR 2.0" in notices
    for filename, size, sha in FILES.values():
        assert sha in licences and f"{size:,}" in licences
        assert filename in licences
    assert REVISION in licences
    notice = (ROOT / "src/localsr/video_models/kandinsky_vsr/NOTICE.md").read_text("utf-8")
    assert "MIT" in notice and "Apache-2.0" in notice


@pytest.mark.parametrize("scale", [2, 2.25, 4])
@pytest.mark.parametrize(
    ("free_gib", "name"),
    [
        (8, "stream-8"),
        (7.2, "stream-8"),
        (6, "stream-8"),
        (4, "stream-4"),
        (3.5, "stream-4"),
        (3, "stream-3"),
    ],
)
def test_low_vram_auto_picks_a_plan_that_fits_the_card_budget(monkeypatch, scale, free_gib, name):
    budget = int(free_gib * GIB)
    _fake_gpu(monkeypatch, "cuda")
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (budget, "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    engine = KandinskyVSREngine("", "cuda", files=files, model_scale=scale)
    assert engine.plan.name == name
    assert engine.plan.staged and engine.plan.stream_blocks
    assert engine.plan.window == plans.RESIDENT.window
    assert engine.plan.overlap == plans.RESIDENT.overlap
    assert bool(engine.plan.decode_tile) == (name in {"stream-4", "stream-3"})
    assert plans.plan_need_bytes(engine.plan, "cuda", scale) <= budget
    engine.close()


def test_low_vram_refusal_reports_the_smallest_plan_need(monkeypatch):
    budget = int(2.5 * GIB)
    _fake_gpu(monkeypatch, "cuda")
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (budget, "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    plan, need = plans.choose_plan(budget, "cuda", 4)
    assert plan is None
    assert budget < need <= int(3.5 * GIB)
    with pytest.raises(TemporalEngineUnavailable) as exc:
        KandinskyVSREngine("", "cuda", files=files, model_scale=4)
    assert f"{need / GIB:.1f} GB of free graphics memory for 4x" in str(exc.value)
    assert "2.5 GB is free (measured)" in str(exc.value)


def test_streamed_q8_transformer_matches_resident_and_keeps_its_host_weights():
    from localsr.image_models.kandinsky_sr.engine import Q8Linear

    transformer, _, _ = _tiny_parts(31)
    blocks = transformer.visual_transformer_blocks
    state = torch.Generator().manual_seed(97)
    for block in blocks:
        q8 = Q8Linear(64, 64, torch.float32)
        q8.direct = True
        q8.qweight = torch.randint(-127, 128, (64, 64), dtype=torch.int8, generator=state)
        q8.scales = torch.rand((64, 2), generator=state).half() / 128
        block.self_attention.to_query = q8
    kp.use_sdpa_attention(transformer, 64)
    before = {name: tensor.clone() for name, tensor in transformer.state_dict().items()}
    clip = torch.randn(1, 3, 8, 8, 9, generator=state)
    timestep = torch.tensor([500.0])
    with torch.no_grad():
        resident = transformer(clip, timestep, return_dict=False)[0]
        for _ in range(2):
            with kp.stream_dit(transformer, torch.device("cpu")):
                streamed = transformer(clip, timestep, return_dict=False)[0]
                torch.testing.assert_close(streamed, resident, atol=0, rtol=0)
        assert transformer.visual_transformer_blocks is blocks
        for name, value in transformer.state_dict().items():
            assert torch.equal(value, before[name]), name


def test_banded_decoder_keeps_full_tile_arithmetic():
    models, _ = _tiny_models(27)
    latents = torch.randn(1, 4, 3, 4, 6, generator=torch.Generator().manual_seed(9))
    with torch.no_grad(), kp.lean_decoder(models.vae.decoder):
        reference = kp.decode_latents(models.vae, latents, 4)
        with kp.band_convolutions(models.vae.decoder, rows=7):
            actual = kp.decode_latents(models.vae, latents, 4)
        again = kp.decode_latents(models.vae, latents, 4)
    torch.testing.assert_close(actual, reference, atol=1e-5, rtol=1e-5)
    assert torch.equal(again, reference)


def test_kandinsky_vsr_catalog_requires_8_gb_cuda_and_16_gb_rocm_and_mac():
    from localsr.core.video_memory import preview_video_bundle

    model = VIDEO_CATALOG_BY_ID["kandinsky_vsr_2_q8"]
    manifest = json.loads(
        (ROOT / "desktop/src-tauri/resources/model-catalog.json").read_text(encoding="utf-8")
    )
    entry = next(m for m in manifest["video_models"] if m["model_id"] == model.model_id)
    assert model.min_vram_gb == entry["min_vram_gb"] == 8
    assert model.min_rocm_vram_gb == entry["min_rocm_vram_gb"] == 16
    assert model.min_unified_memory_gb == entry["min_unified_memory_gb"] == 16

    cuda_8 = preview_video_bundle(
        model,
        device_id="cuda:0",
        device_type="cuda",
        video_engines=("kandinsky_vsr",),
        total_gpu_bytes=8 * GIB,
        free_gpu_bytes=int(7.2 * GIB),
        total_ram_bytes=16 * GIB,
        free_ram_bytes=int(11.2 * GIB),
    )
    assert cuda_8.admitted is True

    rocm_12 = preview_video_bundle(
        model,
        device_id="cuda:0",
        device_type="rocm",
        video_engines=("kandinsky_vsr",),
        total_gpu_bytes=12 * GIB,
        free_gpu_bytes=int(10.8 * GIB),
        total_ram_bytes=16 * GIB,
        free_ram_bytes=int(11.2 * GIB),
    )
    assert rocm_12.admitted is False
    assert rocm_12.reason_code == "gpu_too_small"
    assert "16 GB" in rocm_12.reason

    rocm_16 = preview_video_bundle(
        model,
        device_id="cuda:0",
        device_type="rocm",
        video_engines=("kandinsky_vsr",),
        total_gpu_bytes=16 * GIB,
        free_gpu_bytes=int(14.4 * GIB),
        total_ram_bytes=16 * GIB,
        free_ram_bytes=int(11.2 * GIB),
    )
    assert rocm_16.admitted is True


@pytest.mark.parametrize("scale", [2, 4])
def test_streamed_pipeline_matches_resident_and_reuses_partial_vae_halves(monkeypatch, scale):
    plan = replace(TINY_STAGED, stream_blocks=True, stream_upscaler=True, host_decode_cache=True)
    engine, reads = _staged_engine(monkeypatch, plan, {"bytes": 10**12})
    real_read = kp.load_vae

    def read_partial(*args, parts, **kwargs):
        vae = real_read(*args, parts=parts, **kwargs)
        for part in set(kp.VAE_PARTS) - set(parts):
            vae.get_submodule(part).to("meta")
        return vae

    monkeypatch.setattr(kp, "load_vae", read_partial)
    monkeypatch.setattr(kp, "_available_host_ram_bytes", lambda: 32 * GIB)
    engine.models.host_cache = True
    frames = _frames(14, 48, 32)
    resolution = 32 * scale
    models, _ = _tiny_models()
    resident = KandinskyVSREngine.from_models(
        models, plans.KVSRPlan("test", window=9, overlap=4, vae_segment=4, attention_chunk=128)
    )
    # The streamed decoder convolves in row bands. On macOS the CPU convolution rounds a band
    # differently from the whole tile (one pixel off by one here), so the resident reference
    # uses the same bands; test_banded_decoder_keeps_full_tile_arithmetic bounds that gap.
    with kp.band_convolutions(models.vae.decoder):
        reference = resident.process_frames(frames, resolution=resolution)

    for _ in range(2):
        outputs = engine.process_frames(frames, resolution=resolution)
        for output, expected in zip(outputs, reference, strict=True):
            np.testing.assert_array_equal(output, expected)
    assert reads == ["encoder", f"upscaler x{scale}", "transformer", "decoder"]
    assert engine.models.stage_host_cache_hits == 4


@pytest.mark.parametrize(("height", "width"), [(12, 16), (16, 12)])
def test_rectangular_decoder_pieces_follow_the_tile_orientation(monkeypatch, height, width):
    latents = torch.rand(1, 3, 2, height, width)
    seen = []

    def decode(_vae, sample, _segment):
        seen.append(sample.shape[-2:])
        return sample.repeat_interleave(16, dim=-2).repeat_interleave(16, dim=-1)

    monkeypatch.setattr(kp, "decode_latents", decode)
    result = kp.decode_tiled(None, latents, 4, (8, 12))
    assert seen == [(8, 12) if height < width else (12, 8)] * 4
    expected = latents.repeat_interleave(16, dim=-2).repeat_interleave(16, dim=-1)
    torch.testing.assert_close(result, expected)


# ----- continuation: plan order, host-RAM admission, mmap loaders, bench device index -----------


@pytest.mark.parametrize("scale", [2, 4])
@pytest.mark.parametrize("free_gib", [15.85, 14.5, 10.5])
def test_discrete_cards_below_lean_prefer_stream_8_over_short_tiled_and_staged(scale, free_gib):
    """On 16 GB and 12 GB discrete GPUs with ample host RAM, auto prefers stream-8
    (33-frame window, full tile, faster on T4) over short-tiled and staged."""
    budget = int(free_gib * GIB)
    picked, need = plans.choose_plan(budget, "cuda", scale)
    assert picked is plans.STREAM_8
    assert need <= budget
    # Apple MPS never uses short-tiled and keeps its existing staged ladder.
    assert plans.SHORT_TILED not in plans.LADDERS["mps"]
    assert plans.LADDERS["mps"] == (plans.MAC_STAGED, plans.MAC_SHORT)


@pytest.mark.parametrize("scale", [2, 4])
def test_host_ram_check_steps_down_to_lighter_stream_then_short_tiled_or_refuses(
    monkeypatch, scale
):
    """Host-RAM admission picks stream-8 when RAM fits, steps down to stream-4 under tight
    RAM, falls back to short-tiled only when no stream plan fits, and refuses cleanly when
    system memory is too low for every VRAM-fitting plan."""
    assert plans.plan_host_need_bytes(plans.STREAM_8, "cuda", scale) > plans.plan_host_need_bytes(
        plans.STREAM_4, "cuda", scale
    )
    assert plans.plan_host_need_bytes(plans.STREAM_4, "cuda", scale) > plans.plan_host_need_bytes(
        plans.SHORT_TILED, "cuda", scale
    )

    # 16 GB GPU (14.5 GiB free VRAM):
    vram_16 = int(14.5 * GIB)
    assert plans.choose_plan(vram_16, "cuda", scale, host_free_bytes=8 * GIB)[0] is plans.STREAM_8
    assert (
        plans.choose_plan(vram_16, "cuda", scale, host_free_bytes=int(3.0 * GIB))[0]
        is plans.STREAM_4
    )
    assert (
        plans.choose_plan(vram_16, "cuda", scale, host_free_bytes=int(1.5 * GIB))[0]
        is plans.SHORT_TILED
    )

    # 8 GB GPU (7.2 GiB free VRAM): tight host RAM steps down to stream-4; ultra-tight refuses.
    vram_8 = int(7.2 * GIB)
    assert plans.choose_plan(vram_8, "cuda", scale, host_free_bytes=8 * GIB)[0] is plans.STREAM_8
    assert (
        plans.choose_plan(vram_8, "cuda", scale, host_free_bytes=int(3.0 * GIB))[0]
        is plans.STREAM_4
    )
    assert plans.choose_plan(vram_8, "cuda", scale, host_free_bytes=int(0.8 * GIB))[0] is None

    _fake_gpu(monkeypatch, "cuda")
    monkeypatch.setattr(kvsr_engine, "free_memory", lambda _d: (vram_8, "measured"))
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    with pytest.raises(TemporalEngineUnavailable, match=r"system memory.*0\.8 GB is available"):
        KandinskyVSREngine(
            "", "cuda", files=files, model_scale=scale, host_free_bytes=int(0.8 * GIB)
        )

    # OOM step-down from stream-3 never steps UP in VRAM to short/short-tiled/staged.
    assert plans.next_smaller_plan(plans.STREAM_3, "cuda", scale) is None


def test_bench_cap_device_resolves_default_cuda_device_index(monkeypatch):
    """cap_device must pass a concrete CUDA device index (not unindexed torch.device('cuda'))."""
    import importlib.util
    import sys

    script = ROOT / "scripts/bench_kandinsky_vsr_caps.py"
    spec = importlib.util.spec_from_file_location("bench_kandinsky_vsr_caps", script)
    module = importlib.util.module_from_spec(spec)
    scripts_dir = str(ROOT / "scripts")
    added = scripts_dir not in sys.path
    if added:
        sys.path.insert(0, scripts_dir)
    try:
        spec.loader.exec_module(module)
    finally:
        if added:
            sys.path.remove(scripts_dir)

    seen = []

    def fake_set_fraction(fraction, device=None):
        if isinstance(device, torch.device) and device.index is None:
            raise ValueError("Expected a cuda device with a specified index or an integer")
        seen.append((fraction, device))

    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda _d: (14 * GIB, 16 * GIB))
    monkeypatch.setattr(torch.cuda, "current_device", lambda: 0)
    monkeypatch.setattr(torch.cuda, "set_per_process_memory_fraction", fake_set_fraction)
    budget, free = module.cap_device(torch.device("cuda"), 4.0)
    assert budget == 4 * GIB and free == 14 * GIB
    assert seen == [(0.25, 0)]


def test_mapped_gguf_and_safetensors_keep_file_views_and_match_copied(tmp_path, monkeypatch):
    """Mapped KVSR loaders avoid copying weights into anonymous host RAM and keep outputs."""
    import gguf
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_sr.lowmem import MappedQ8Linear

    transformer, vae, bank = _tiny_parts(41)
    monkeypatch.setattr(kp, "_empty_transformer", lambda: _tiny_parts(0)[0])
    monkeypatch.setattr(kp, "_empty_vae", lambda: _tiny_parts(0)[1])

    # 1) Write a tiny real Q8_0 GGUF for the transformer.
    gguf_path = tmp_path / "tiny.gguf"
    writer = gguf.GGUFWriter(str(gguf_path), kp.GGUF_ARCHITECTURE)
    for name, tensor in transformer.state_dict().items():
        if name.startswith("visual_rope_embeddings."):
            continue
        arr = tensor.detach().cpu().float().numpy()
        owner_name, _, attr = name.rpartition(".")
        owner = transformer.get_submodule(owner_name) if owner_name else transformer
        if attr == "weight" and isinstance(owner, torch.nn.Linear) and owner.in_features % 32 == 0:
            blocks = arr.reshape(owner.out_features, owner.in_features // 32, 32)
            scales = np.max(np.abs(blocks), axis=-1, keepdims=True) / 127.0
            scales = np.where(scales == 0, 1.0, scales).astype(np.float16)
            quants = np.clip(np.round(blocks / scales.astype(np.float32)), -127, 127).astype(
                np.int8
            )
            packed = np.empty((owner.out_features, owner.in_features // 32, 34), dtype=np.uint8)
            packed[..., :2] = scales.view(np.uint8)
            packed[..., 2:] = quants.view(np.uint8)
            writer.add_tensor(
                name,
                packed.reshape(owner.out_features, -1),
                raw_dtype=gguf.GGMLQuantizationType.Q8_0,
            )
        else:
            writer.add_tensor(name, arr)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_tensors_to_file()
    writer.close()

    copied = kp.load_gguf_transformer(gguf_path, torch.device("cpu"), torch.float32)
    readers = []

    class RecordingReader(gguf.GGUFReader):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            readers.append(self)

    monkeypatch.setattr(gguf, "GGUFReader", RecordingReader)
    mapped = kp.load_gguf_transformer(gguf_path, torch.device("cpu"), torch.float32, mapped=True)
    mapped_layers = [m for m in mapped.modules() if isinstance(m, MappedQ8Linear)]
    assert mapped_layers
    start = readers[0].data.ctypes.data
    end = start + readers[0].data.nbytes
    assert all(start <= layer.raw.data_ptr() < end for layer in mapped_layers)
    clip = torch.randn(1, 3, 8, 8, 9, generator=torch.Generator().manual_seed(5))
    timestep = torch.tensor([500.0])
    with torch.no_grad():
        torch.testing.assert_close(
            mapped(clip, timestep, return_dict=False)[0],
            copied(clip, timestep, return_dict=False)[0],
            atol=0,
            rtol=0,
        )

    # 2) Write BF16 KVAE safetensors; mapped=True keeps BF16 views and casts per layer on upload.
    vae_path = tmp_path / "kvae.safetensors"
    save_file({k: v.to(torch.bfloat16) for k, v in vae.state_dict().items()}, str(vae_path))
    dec_mapped = kp.load_vae(
        vae_path, torch.device("cpu"), torch.float32, parts=("decoder",), mapped=True
    )
    assert all(p.dtype == torch.bfloat16 for p in dec_mapped.decoder.parameters())
    assert kp._dtype_of(dec_mapped.decoder) == torch.float32
    dec_copied = kp.load_vae(
        vae_path, torch.device("cpu"), torch.float32, parts=("decoder",), mapped=False
    )
    latents = torch.randn(1, 4, 2, 4, 6, generator=torch.Generator().manual_seed(7))
    with torch.no_grad():
        ref = kp.decode_latents(dec_copied, latents, 4)
        with kp.stream_layer_weights(dec_mapped.decoder, torch.device("cpu"), dtype=torch.float32):
            got = kp.decode_latents(dec_mapped, latents, 4)
    torch.testing.assert_close(got, ref, atol=0, rtol=0)


def test_streamed_discrete_plans_disable_host_cache_and_release_stages(monkeypatch):
    """Streamed discrete plans keep host_cache off (relying on mmap views instead of pinning
    all four stages in host RAM) while non-streamed staged plans retain host_cache."""
    _fake_gpu(monkeypatch, "cuda")
    files = {role: Path(role) for role in kvsr_engine.ROLES}
    stream_engine = KandinskyVSREngine(
        "", "cuda", files=files, plan=plans.STREAM_8, free_bytes=14 * GIB
    )
    assert stream_engine.models.host_cache is False
    stream_engine.close()

    staged_engine = KandinskyVSREngine(
        "", "cuda", files=files, plan=plans.STAGED, free_bytes=14 * GIB
    )
    assert staged_engine.models.host_cache is True
    staged_engine.close()


def test_pin_module_cpu_skips_unmaterialised_meta_tensors():
    """Pinning a module whose unused half or buffer remains on meta must not raise
    NotImplementedError while keeping materialised weights intact on CPU."""
    _, vae, _ = _tiny_parts(53)
    vae.decoder.to("meta")
    vae.encoder.register_buffer("unmaterialised_buf", torch.empty(4, device="meta"))
    before = {name: p.detach().clone() for name, p in vae.encoder.named_parameters()}

    kp._pin_module_cpu(vae, pin=False)

    assert all(p.device.type == "cpu" for p in vae.encoder.parameters())
    assert all(p.device.type == "meta" for p in vae.decoder.parameters())
    assert vae.encoder.unmaterialised_buf.device.type == "meta"
    for name, param in vae.encoder.named_parameters():
        assert torch.equal(param, before[name]), name

    # Cached stage restore via _take_staged also skips meta tensors cleanly.
    transformer, _, _ = _tiny_parts(53)
    models = kp.KVSRModels(
        transformer=transformer,
        vae=None,
        device=torch.device("cpu"),
        dtype=torch.float32,
        staged=True,
        host_cache=True,
        transformer_path=Path("t"),
        vae_path=Path("v"),
    )
    models._cached_stages["encoder"] = vae
    restored = models._take_staged("encoder", lambda _where: vae)
    assert restored is vae
    assert models.stage_host_cache_hits == 1
    assert restored.encoder.unmaterialised_buf.device.type == "meta"


@pytest.mark.parametrize("plan_base", [plans.STAGED, plans.STAGED_SMALL])
def test_non_streamed_staged_host_cache_with_partial_meta_vae(monkeypatch, plan_base):
    """Non-streamed staged / staged-small plans with host_cache=True keep partial-meta VAEs
    working across chunks without copying out of the unloaded half's meta tensors."""
    plan = replace(
        TINY_STAGED,
        name=plan_base.name,
        window=9,
        overlap=4,
        chunk_windows=1,
        decode_tile=0,
    )
    monkeypatch.setattr(kp, "_available_host_ram_bytes", lambda: 32 * GIB)
    engine, reads = _staged_engine(monkeypatch, plan, {"bytes": 10**12})
    engine.models.host_cache = True
    frames = _frames(14, 64, 48)
    reference = _tiny_engine().process_frames(frames, resolution=96)

    outputs = engine.process_frames(frames, resolution=96)
    for got, want in zip(outputs, reference, strict=True):
        np.testing.assert_array_equal(got, want)
    assert reads == ["encoder", "upscaler x2", "transformer", "decoder"]
    assert engine.models.stage_host_cache_hits == 4
    cached_enc = engine.models._cached_stages["encoder"]
    cached_dec = engine.models._cached_stages["decoder"]
    assert all(p.device.type == "cpu" for p in cached_enc.encoder.parameters())
    assert all(p.device.type == "meta" for p in cached_enc.decoder.parameters())
    assert all(p.device.type == "meta" for p in cached_dec.encoder.parameters())
    assert all(p.device.type == "cpu" for p in cached_dec.decoder.parameters())


def test_plan_boundary_between_8_and_12_gib_across_host_ram_tiers():
    """Between 8 and 12 GiB free VRAM, normal and moderate host RAM pick stream-8 / stream-4
    consistently (no jump to short-tiled or staged); tight host RAM falls back to short-tiled
    at 12 GiB 2x, staged at 9.5-12 GiB, and refuses cleanly at 8 GiB."""
    for scale in (2, 4):
        for gib in (8.0, 9.5, 11.0, 12.0):
            picked, _ = plans.choose_plan(int(gib * GIB), "cuda", scale, host_free_bytes=16 * GIB)
            assert picked is plans.STREAM_8
            picked_mod, _ = plans.choose_plan(
                int(gib * GIB), "cuda", scale, host_free_bytes=int(3.0 * GIB)
            )
            assert picked_mod is plans.STREAM_4

    tight_ram = int(1.5 * GIB)
    assert plans.choose_plan(12 * GIB, "cuda", 2, host_free_bytes=tight_ram)[0] is plans.SHORT_TILED
    assert plans.choose_plan(12 * GIB, "cuda", 4, host_free_bytes=tight_ram)[0] is plans.STAGED
    assert plans.choose_plan(10 * GIB, "cuda", 2, host_free_bytes=tight_ram)[0] is plans.STAGED
    assert plans.choose_plan(10 * GIB, "cuda", 4, host_free_bytes=tight_ram)[0] is plans.STAGED
    assert plans.choose_plan(8 * GIB, "cuda", 2, host_free_bytes=tight_ram)[0] is None
    assert plans.choose_plan(8 * GIB, "cuda", 4, host_free_bytes=tight_ram)[0] is None
