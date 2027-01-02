"""The MLX FlashVSR path keeps each GPU launch short (GitHub #216) without changing its output.

A launch that runs for seconds cannot be context-switched; macOS then kills it and can restart
the whole GPU ("CDM Kill timeout"). These tests shrink the launch budget so small synthetic
inputs exercise the splitting, then check the split result against the one-launch result.
"""

from __future__ import annotations

import itertools

import pytest

from localsr.core import video_engines


def _require_mlx():
    if not video_engines.mlx_installed():
        pytest.skip("MLX is only available on Apple Silicon (macOS arm64)")
    if not video_engines.mlx_usable():
        pytest.skip("MLX is not usable on this Mac")


@pytest.mark.parametrize(
    ("total", "cost", "multiple", "budget"),
    [
        (240, 3.0, 1, 10.0),
        (240, 3.0, 4, 10.0),
        (7, 100.0, 1, 10.0),
        (30720, 27.5e6, 1024, float(1 << 37)),
        (100, 1.0, 1, 1e9),
        (5, 4.0, 8, 10.0),
    ],
)
def test_chunk_ranges_cover_in_order_within_budget(total, cost, multiple, budget):
    _require_mlx()
    from localsr.video_models.flashvsr.mlx_flashvsr.launches import chunk_ranges

    ranges = chunk_ranges(total, cost, multiple=multiple, max_cost=budget)
    assert ranges[0][0] == 0 and ranges[-1][1] == total
    assert all(prev[1] == nxt[0] for prev, nxt in itertools.pairwise(ranges))
    for start, stop in ranges[:-1]:
        assert (stop - start) % multiple == 0
    for start, stop in ranges:
        assert stop > start
        # Over budget only when a single group of `multiple` items already is.
        assert (stop - start) * cost <= budget or stop - start <= multiple
    assert chunk_ranges(0, cost, multiple=multiple, max_cost=budget) == []


def _random_attention_inputs(heads: int, l_q: int, l_kv: int, seed: int = 0):
    import mlx.core as mx

    keys = mx.random.split(mx.random.key(seed), 4)
    # Transposed views like flash_attention's (B, L, H, D) -> (B, H, L, D).
    q = (
        mx.random.normal((1, l_q, heads, 128), key=keys[0])
        .astype(mx.bfloat16)
        .transpose(0, 2, 1, 3)
    )
    k = (
        mx.random.normal((1, l_kv, heads, 128), key=keys[1])
        .astype(mx.bfloat16)
        .transpose(0, 2, 1, 3)
    )
    v = (
        mx.random.normal((1, l_kv, heads, 128), key=keys[2])
        .astype(mx.bfloat16)
        .transpose(0, 2, 1, 3)
    )
    mask = mx.random.uniform(shape=(1, heads, l_q // 128, l_kv // 128), key=keys[3]) < 0.5
    mask[:, 0, 1, :] = False  # an empty row must come out as zeros in every split
    mx.eval(q, k, v, mask)
    return q, k, v, mask


def _without_matrix_units(monkeypatch):
    """What every Mac before the M5 runs."""
    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_nax

    monkeypatch.setattr(block_sparse_nax, "available", lambda: False)
    monkeypatch.setattr(block_sparse_nax, "usable", lambda: False)


def _record_kernel_launches(monkeypatch, bsa):
    _without_matrix_units(monkeypatch)
    launches = []
    real_get = bsa._get_kernel

    def get_recording_kernel():
        kernel = real_get()

        def launch(**kwargs):
            launches.append(kwargs["grid"])
            return kernel(**kwargs)

        return launch

    monkeypatch.setattr(bsa, "_get_kernel", get_recording_kernel)
    return launches


def test_block_sparse_attention_splits_launches_and_keeps_output_identical(monkeypatch):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_attn as bsa
    from localsr.video_models.flashvsr.mlx_flashvsr import launches

    q, k, v, mask = _random_attention_inputs(heads=3, l_q=512, l_kv=768)
    n_kb = 768 // 128
    tile_flops = n_kb * 32 * 128 * 128 * 4  # worst case: one 32-row q tile attends every kv block
    recorded = _record_kernel_launches(monkeypatch, bsa)

    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", float(1 << 60))
    whole = bsa.block_sparse_attention_metal(q, k, v, mask)
    mx.eval(whole)
    assert len(recorded) == 1

    recorded.clear()
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 5 * tile_flops)
    split = bsa.block_sparse_attention_metal(q, k, v, mask)
    mx.eval(split)

    n_tiles = 3 * 512 // 32
    assert len(recorded) == -(-n_tiles // 5)
    threadgroup = 128
    assert all(grid[0] // threadgroup * tile_flops <= 5 * tile_flops for grid in recorded)
    assert sum(grid[0] // threadgroup for grid in recorded) == n_tiles
    assert split.shape == whole.shape and split.dtype == whole.dtype
    assert bool(mx.array_equal(split, whole).item())
    assert float(mx.max(mx.abs(split[:, 0, 128:256].astype(mx.float32))).item()) == 0.0


def test_block_sparse_attention_matches_dense_reference_when_split(monkeypatch):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import attention, launches
    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_attn as bsa

    _without_matrix_units(monkeypatch)
    q, k, v, mask = _random_attention_inputs(heads=2, l_q=256, l_kv=512, seed=3)
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 3 * 4 * 32 * 128 * 128 * 4)
    split = bsa.block_sparse_attention_metal(q, k, v, mask)
    dense = attention._block_sparse_attention_dense(q, k, v, mask)
    mx.eval(split, dense)
    diff = mx.max(mx.abs(split.astype(mx.float32) - dense.astype(mx.float32)))
    assert float(diff.item()) < 0.05


def test_block_sparse_attention_reporter_tile_launches_stay_within_budget(monkeypatch):
    """A 1280x1024 tile (64 GB Mac, 480p -> 960p): every launch fits the budget."""
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_attn as bsa
    from localsr.video_models.flashvsr.mlx_flashvsr import launches

    grids = []

    def fake_kernel(**kwargs):
        grids.append(kwargs["grid"])
        return [mx.zeros(kwargs["output_shapes"][0], dtype=kwargs["output_dtypes"][0])]

    _without_matrix_units(monkeypatch)
    monkeypatch.setattr(bsa, "_get_kernel", lambda: fake_kernel)
    tokens = (1024 // 16) * (1280 // 16)
    for l_q, l_kv in ((6 * tokens, 6 * tokens), (2 * tokens, 8 * tokens)):  # step 0, streaming step
        grids.clear()
        q = mx.zeros((1, 12, l_q, 128), dtype=mx.bfloat16)
        kv = mx.zeros((1, 12, l_kv, 128), dtype=mx.bfloat16)
        mask = mx.ones((1, 12, l_q // 128, l_kv // 128), dtype=mx.bool_)
        out = bsa.block_sparse_attention_metal(q, kv, kv, mask)
        assert out.shape == q.shape
        worst = [g[0] // 128 * (l_kv // 128) * 32 * 128 * 128 * 4 for g in grids]
        assert len(grids) > 1
        assert max(worst) <= launches.MAX_LAUNCH_FLOPS
        assert sum(g[0] // 128 for g in grids) == 12 * l_q // 32


@pytest.mark.parametrize(
    ("architecture", "macos", "expected"),
    [
        ("applegpu_g17s", "27.3", True),  # M5 Max
        ("applegpu_g18g", "26.2", True),  # M6
        ("applegpu_g17g", "26.1", False),  # the system is too old
        ("applegpu_g16s", "27.3", False),  # M4 Max
        ("applegpu_g17p", "27.3", False),  # a phone needs generation 18
        ("applegpu_g18p", "27.3", True),
        ("", "27.3", False),
        ("applegpu_g17s", "", False),
    ],
)
def test_matrix_units_are_recognized_like_mlx_does(architecture, macos, expected):
    _require_mlx()
    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_nax

    assert block_sparse_nax.has_matrix_units(architecture, macos) is expected


@pytest.mark.parametrize("dtype", ["bfloat16", "float16"])
def test_matrix_unit_attention_matches_dense_in_any_split(monkeypatch, dtype):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import attention, block_sparse_nax
    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_attn as bsa

    block_sparse_nax.usable.cache_clear()
    if not block_sparse_nax.usable():
        pytest.skip("this Mac's GPU has no matrix units")
    q, k, v, mask = _random_attention_inputs(heads=3, l_q=512, l_kv=768, seed=5)
    q, k, v = (a.astype(getattr(mx, dtype)) for a in (q, k, v))
    whole = bsa.block_sparse_attention_metal(q, k, v, mask)
    tile_flops = 4 * 64 * (768 // 128) * 128 * 128
    monkeypatch.setattr(block_sparse_nax, "MAX_LAUNCH_FLOPS", 5 * tile_flops)
    split = bsa.block_sparse_attention_metal(q, k, v, mask)
    dense = attention._block_sparse_attention_dense(q, k, v, mask)
    mx.eval(whole, split, dense)
    assert split.shape == q.shape and split.dtype == q.dtype
    assert bool(mx.array_equal(split, whole).item())
    assert float(mx.max(mx.abs(split[:, 0, 128:256].astype(mx.float32))).item()) == 0.0
    diff = mx.max(mx.abs(split.astype(mx.float32) - dense.astype(mx.float32)))
    assert float(diff.item()) < 0.05


@pytest.mark.parametrize("failure", ["raises", "wrong", "nan"])
def test_a_matrix_unit_kernel_that_fails_its_check_is_not_used(monkeypatch, failure):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_nax

    def broken(**kwargs):
        if failure == "raises":
            raise RuntimeError("Unable to build metal library from source")
        value = 1.0 if failure == "wrong" else float("nan")
        return [mx.full(kwargs["output_shapes"][0], value, dtype=kwargs["output_dtypes"][0])]

    monkeypatch.setattr(block_sparse_nax, "has_matrix_units", lambda *_: True)
    monkeypatch.setattr(block_sparse_nax, "get_kernel", lambda: broken)
    block_sparse_nax.usable.cache_clear()
    try:
        assert block_sparse_nax.usable() is False
    finally:
        block_sparse_nax.usable.cache_clear()


def _conv3d_reference(conv, x, cache):
    """CausalConv3d before #216: one MLX conv3d launch."""
    import mlx.core as mx
    import mlx.nn as nn

    pad_wl, pad_wr, pad_ht, pad_hb, pad_tf, pad_tb = conv._padding
    if cache is not None and pad_tf > 0:
        x = mx.concatenate([cache.astype(x.dtype), x], axis=2)
        pad_tf -= cache.shape[2]
    x = mx.pad(
        x, [(0, 0), (0, 0), (pad_tf, pad_tb), (pad_ht, pad_hb), (pad_wl, pad_wr)], mode="edge"
    )
    y = nn.Conv3d.__call__(conv, x.transpose(0, 2, 3, 4, 1))
    return y.transpose(0, 4, 1, 2, 3)


@pytest.mark.parametrize("with_cache", [False, True])
@pytest.mark.parametrize("dtype_name", ["float32", "bfloat16"])
def test_causal_conv3d_split_launches_match_single_conv3d(monkeypatch, with_cache, dtype_name):
    _require_mlx()
    _without_matrix_units(monkeypatch)
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import launches, lq_proj
    from localsr.video_models.flashvsr.mlx_flashvsr.lq_proj import CausalConv3d

    dtype = getattr(mx, dtype_name)
    mx.random.seed(7)
    conv = CausalConv3d(32, 300, (4, 3, 3), stride=(2, 1, 1), padding=(1, 1, 1))
    conv.set_dtype(dtype)
    x = mx.random.normal((1, 32, 4, 12, 20)).astype(dtype)
    cache = mx.random.normal((1, 32, 2, 12, 20)).astype(dtype) if with_cache else None
    mx.eval(conv.parameters(), x, *([cache] if cache is not None else []))
    ref = _conv3d_reference(conv, x, cache)
    mx.eval(ref)

    submits = []
    monkeypatch.setattr(launches, "submit_launch", lambda *a: submits.append(a))
    chunk = lq_proj._CONV_CHANNEL_CHUNK
    # FLOPs of one output row of one channel slice: 2 frames x 20 columns x 36 taps x 32 channels.
    row_flops = 2.0 * 2 * 20 * chunk * 36 * 32
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 5 * row_flops)
    split = conv(x, cache)
    mx.eval(split)
    n_launches = -(-12 // 5) * -(-300 // chunk)
    assert len(submits) == n_launches
    assert split.shape == ref.shape and split.dtype == ref.dtype
    assert bool(mx.array_equal(split, ref).item())

    submits.clear()
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", float(1 << 60))
    small = CausalConv3d(32, 48, (4, 3, 3), stride=(2, 1, 1), padding=(1, 1, 1))
    small.set_dtype(dtype)
    mx.eval(small.parameters())
    one = small(x, cache)
    mx.eval(one)
    assert submits == []  # fits one launch: unchanged single conv3d
    assert bool(mx.array_equal(one, _conv3d_reference(small, x, cache)).item())


def _distance(got, want):
    """Root of the squared error over the size of ``want``."""
    import mlx.core as mx

    got, want = got.astype(mx.float32), want.astype(mx.float32)
    return float(mx.sqrt(mx.mean((got - want) ** 2) / mx.mean(want**2)).item())


@pytest.mark.parametrize("with_cache", [False, True])
@pytest.mark.parametrize("stride", [(2, 1, 1), (1, 2, 2)])
def test_the_matrix_units_conv3d_is_as_exact_as_mlx_conv3d(monkeypatch, with_cache, stride):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_nax, launches
    from localsr.video_models.flashvsr.mlx_flashvsr.lq_proj import CausalConv3d

    monkeypatch.setattr(block_sparse_nax, "available", lambda: True)
    mx.random.seed(7)
    conv = CausalConv3d(32, 300, (4, 3, 3), stride=stride, padding=(1, 1, 1))
    x = mx.random.normal((2, 32, 4, 12, 20))
    cache = mx.random.normal((2, 32, 2, 12, 20)) if with_cache else None
    exact = _conv3d_reference(conv, x, cache)
    mx.eval(exact)
    # An M5's matrix units round even FP32 products; still four times closer than bfloat16.
    assert _distance(conv(x, cache), exact) < 1e-3

    conv.set_dtype(mx.bfloat16)
    x = x.astype(mx.bfloat16)
    cache = cache.astype(mx.bfloat16) if with_cache else None
    conv3d = _distance(_conv3d_reference(conv, x, cache), exact)
    submits = []
    monkeypatch.setattr(launches, "submit_launch", lambda *a: submits.append(a))
    columns, rows = 20 // stride[1], 12 // stride[1]
    # Two videos, every output column, 36 taps of 32 channels into 300.
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 5 * 2.0 * 2 * columns * 36 * 32 * 300)
    split = conv(x, cache)
    mx.eval(split)
    assert len(submits) == split.shape[2] * -(-rows // 5)
    assert split.dtype == mx.bfloat16 and split.shape == exact.shape
    assert _distance(split, exact) < 1.2 * conv3d


@pytest.mark.parametrize("matrix_units", [False, True])
def test_causal_lq_proj_stream_forward_matches_single_launch_convs(monkeypatch, matrix_units):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import block_sparse_nax, launches
    from localsr.video_models.flashvsr.mlx_flashvsr.lq_proj import Causal_LQ4x_Proj, CausalConv3d

    monkeypatch.setattr(block_sparse_nax, "available", lambda: matrix_units)
    mx.random.seed(11)
    proj = Causal_LQ4x_Proj(in_dim=3, out_dim=64, layer_num=2)
    proj.set_dtype(mx.bfloat16)
    video = (mx.random.uniform(shape=(1, 3, 9, 64, 96)) * 2 - 1).astype(mx.bfloat16)
    mx.eval(proj.parameters(), video)

    def run():
        proj.clear_cache()
        outs = []
        for clip in (video[:, :, 0:1], video[:, :, 1:5], video[:, :, 5:9]):
            cur = proj.stream_forward(clip)
            if cur is not None:
                mx.eval(*cur)
                outs.extend(cur)
        return outs

    split_call = CausalConv3d.__call__
    monkeypatch.setattr(
        CausalConv3d, "__call__", lambda self, x, cache_x=None: _conv3d_reference(self, x, cache_x)
    )
    before = run()
    monkeypatch.setattr(CausalConv3d, "__call__", split_call)
    # The FLOPs of one conv2 output row (6 columns, 128 channels, 36 taps, 2048 inputs): every
    # launch of both convs then holds a single output row.
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 2.0 * 6 * 128 * 36 * 2048)
    after = run()
    assert len(before) == len(after) == 4
    if matrix_units:
        assert all(_distance(a, b) < 0.02 for a, b in zip(after, before, strict=True))
    else:
        assert all(bool(mx.array_equal(a, b).item()) for a, b in zip(before, after, strict=True))


@pytest.mark.parametrize(
    ("dim", "ffn_dim", "tokens"), [(128, 256, 4096 + 1024 + 128), (1536, 8960, 6144)]
)
def test_dit_block_ffn_split_over_tokens_is_identical(monkeypatch, dim, ffn_dim, tokens):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr import launches
    from localsr.video_models.flashvsr.mlx_flashvsr.dit import DiTBlock

    mx.random.seed(5)
    blk = DiTBlock(dim, max(1, dim // 128), ffn_dim, 1e-6)
    blk.set_dtype(mx.bfloat16)
    x = mx.random.normal((1, tokens, dim)).astype(mx.bfloat16)
    mod = (mx.random.normal((1, 3, dim)) * 0.1).astype(mx.bfloat16)
    mx.eval(blk.parameters(), x, mod)
    shift, scale, gate = mod[:, 0:1], mod[:, 1:2], mod[:, 2:3]

    submits = []
    monkeypatch.setattr(launches, "submit_launch", lambda *a: submits.append(a))
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", float(1 << 60))
    whole = blk._ffn_residual(x, shift, scale, gate)
    mx.eval(whole)
    assert submits == []

    per_token = 2.0 * dim * ffn_dim
    monkeypatch.setattr(launches, "MAX_LAUNCH_FLOPS", 2048 * per_token)
    split = blk._ffn_residual(x, shift, scale, gate)
    mx.eval(split)
    assert len(submits) == -(-tokens // 2048)
    assert bool(mx.array_equal(split, whole).item())

    reference = blk.gate(x, gate, blk.ffn(blk.norm2(x) * (1 + scale) + shift))
    mx.eval(reference)
    assert bool(mx.array_equal(whole, reference).item())


def test_staging_preserves_random_pipeline_output(tmp_path):
    import weakref

    _require_mlx()
    import mlx.core as mx
    import numpy as np
    import torch
    from mlx.utils import tree_flatten

    from localsr.video_models.flashvsr.mlx_flashvsr.convert import load_torch_state_dict
    from localsr.video_models.flashvsr.mlx_flashvsr.lq_proj import Causal_LQ4x_Proj
    from localsr.video_models.flashvsr.mlx_flashvsr.model import WanModel
    from localsr.video_models.flashvsr.mlx_flashvsr.pipeline import FlashVSRTinyPipeline
    from localsr.video_models.flashvsr.mlx_flashvsr.tcdecoder import build_tcdecoder

    mx.random.seed(54)
    dit = WanModel(dim=128, num_heads=1, num_layers=2, ffn_dim=256, text_dim=128)
    dit.set_dtype(mx.bfloat16)
    dit.fuse_qkv_projections()
    projector = Causal_LQ4x_Proj(in_dim=3, out_dim=128, layer_num=1)
    projector.set_dtype(mx.bfloat16)
    decoder = build_tcdecoder(
        new_channels=(32, 16, 16, 16), dtype=mx.float16, new_latent_channels=16 + 768
    )
    ctx = mx.random.normal((1, 8, 128), dtype=mx.bfloat16)
    video = mx.random.uniform(-1, 1, (1, 3, 33, 128, 128), dtype=mx.bfloat16)
    args = dict(height=128, width=128, num_frames=33, seed=8, LQ_video=video, if_buffer=True)

    dit.LQ_proj_in = projector
    resident = FlashVSRTinyPipeline(dit=dit, tcdecoder=decoder)
    resident.init_cross_kv(context_tensor=ctx)
    expected = resident(**args)
    del dit["LQ_proj_in"]

    def save_checkpoint(module, path):
        state = {}
        for name, value in tree_flatten(module.parameters()):
            array = np.array(value.astype(mx.float32))
            if array.ndim in (4, 5):
                array = np.moveaxis(array, -1, 1)
            state[name] = torch.from_numpy(np.ascontiguousarray(array))
        torch.save(state, path)

    projector_path = tmp_path / "projector.ckpt"
    decoder_path = tmp_path / "decoder.ckpt"
    save_checkpoint(projector, projector_path)
    save_checkpoint(decoder, decoder_path)

    projector_ref = None
    decoder_ref = None

    def load_projector():
        nonlocal projector_ref
        stage = Causal_LQ4x_Proj(in_dim=3, out_dim=128, layer_num=1)
        load_torch_state_dict(stage, projector_path, dtype=mx.bfloat16, mmap=True)
        projector_ref = weakref.ref(stage)
        return stage

    def load_decoder():
        nonlocal decoder_ref
        assert projector_ref is not None and projector_ref() is None
        stage = build_tcdecoder(
            new_channels=(32, 16, 16, 16), dtype=mx.float16, new_latent_channels=16 + 768
        )
        load_torch_state_dict(stage, decoder_path, dtype=mx.float16, mmap=True)
        decoder_ref = weakref.ref(stage)
        return stage

    staged = FlashVSRTinyPipeline(dit=dit, load_projector=load_projector, load_decoder=load_decoder)
    staged.init_cross_kv(context_tensor=ctx)
    actual = staged(**args)

    assert expected.shape == actual.shape == (3, 29, 128, 128)
    assert bool(mx.array_equal(actual, expected).item())
    assert decoder_ref is not None and decoder_ref() is None
    assert staged.TCDecoder is None
    assert "LQ_proj_in" not in staged.dit


@pytest.mark.parametrize("requested", [1, 8, 13, 21])
def test_compact_pipeline_decodes_only_requested_prefix(requested, monkeypatch):
    _require_mlx()
    import mlx.core as mx

    from localsr.video_models.flashvsr.mlx_flashvsr.model import WanModel
    from localsr.video_models.flashvsr.mlx_flashvsr.pipeline import FlashVSRTinyPipeline
    from localsr.video_models.flashvsr.mlx_flashvsr.tcdecoder import build_tcdecoder

    mx.random.seed(32)
    dit = WanModel(dim=128, num_heads=1, num_layers=1, ffn_dim=256, text_dim=128)
    dit.set_dtype(mx.bfloat16)
    decoder = build_tcdecoder(
        new_channels=(16, 16, 16, 16), dtype=mx.float16, new_latent_channels=16 + 768
    )
    pipe = FlashVSRTinyPipeline(dit=dit, tcdecoder=decoder)
    pipe.init_cross_kv(context_tensor=mx.random.normal((1, 8, 128), dtype=mx.bfloat16))
    video = mx.random.uniform(-1, 1, (1, 3, 25, 128, 128), dtype=mx.bfloat16)
    args = dict(height=128, width=128, num_frames=25, seed=8, LQ_video=video, if_buffer=True)
    expected = pipe(**args)
    calls = []
    original = decoder.decode_video

    def record(latents, **kwargs):
        calls.append((latents.shape[1], kwargs["cond"].shape[2]))
        return original(latents, **kwargs)

    monkeypatch.setattr(decoder, "decode_video", record)
    actual = pipe(**args, output_frames=requested)
    needed = (requested + 6) // 4
    assert calls == [(needed, 4 * needed - 3)]
    assert actual.shape == (3, requested, 128, 128)
    assert bool(mx.array_equal(expected[:, :requested], actual).item())
