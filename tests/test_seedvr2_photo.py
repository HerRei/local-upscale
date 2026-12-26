"""SeedVR2 Recover (Labs): the single-photo path, its tiles and seams, and its memory gate."""

from __future__ import annotations

import numpy as np
import pytest

from localsr.core import seedvr2_photo as sp

GIB = 1024**3


def _photo(height: int, width: int, seed: int = 0) -> np.ndarray:
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:height, 0:width]
    base = np.stack([x * 255 / max(1, width - 1), y * 255 / max(1, height - 1), (x + y) % 256], -1)
    return np.clip(base + rng.normal(0, 12, base.shape), 0, 255).astype(np.uint8)


def _nearest(scale: int):
    calls: list[tuple[int, int]] = []

    def run(tile: np.ndarray) -> np.ndarray:
        calls.append(tile.shape[:2])
        return np.repeat(np.repeat(tile, scale, 0), scale, 1)

    return run, calls


# ---------------------------------------------------------------- engine feature


def test_engine_advertises_recover_only_with_the_seedvr2_engine():
    """The Labs switch is the user's (Settings > Labs, kept by the host); the engine lists
    what it can run."""
    from localsr.worker import server

    assert sp.FEATURE in server._engine_features(video_engines=["seedvr2"])
    # The photo path runs the SeedVR2 video engine's code: no engine, no feature.
    assert sp.FEATURE not in server._engine_features(video_engines=[])


# ---------------------------------------------------------------- photo path


def test_small_photo_is_one_frame_through_the_engine():
    image = _photo(176, 224)
    run, calls = _nearest(4)
    out = sp.recover(image, 4, run, tile_pixels=2_000_000, overlap=64)
    assert calls == [(176, 224)]
    assert out.shape == (704, 896, 3) and out.dtype == np.uint8
    np.testing.assert_array_equal(out, np.repeat(np.repeat(image, 4, 0), 4, 1))


def test_engine_rounding_is_brought_back_onto_the_scale_grid():
    image = _photo(101, 77)

    def rounded(tile: np.ndarray) -> np.ndarray:  # SeedVR2 rounds odd sizes to its own grid
        h, w = tile.shape[:2]
        return np.zeros(((h * 2 + 15) // 16 * 16, (w * 2 + 15) // 16 * 16, 3), np.uint8)

    assert sp.recover(image, 2, rounded, tile_pixels=4_000_000, overlap=32).shape == (202, 154, 3)


def test_engine_runner_asks_seedvr2_for_one_frame_at_the_scaled_short_edge():
    seen: dict = {}

    class FakeEngine:
        def process_frames(self, frames, **kwargs):
            seen.update(kwargs, count=len(frames))
            h, w = frames[0].shape[:2]
            return [np.zeros((h * 4, w * 4, 3), np.uint8)]

    run = sp.engine_runner(FakeEngine(), 4, seed=7)
    out = run(_photo(30, 50))
    assert out.shape == (120, 200, 3)
    assert seen["count"] == 1 and seen["batch_size"] == 1
    assert seen["resolution"] == 120 and seen["seed"] == 7


# ---------------------------------------------------------------- tiles and seams


@pytest.mark.parametrize(
    ("width", "height", "tile", "overlap", "align"),
    [
        (1000, 750, 256, 32, 4),
        (4000, 3000, 512, 64, 8),
        (513, 129, 128, 16, 4),
        (64, 64, 512, 32, 4),
    ],
)
def test_tiles_cover_the_photo_and_overlap(width, height, tile, overlap, align):
    boxes = sp.plan_tiles(width, height, tile, overlap, align=align)
    covered = np.zeros((height, width), bool)
    for x0, y0, x1, y1 in boxes:
        assert 0 <= x0 < x1 <= width and 0 <= y0 < y1 <= height
        assert x1 - x0 <= tile and y1 - y0 <= tile
        assert x0 % align == 0 and y0 % align == 0
        covered[y0:y1, x0:x1] = True
    assert covered.all()
    xs = sorted({(b[0], b[2]) for b in boxes})
    for (a0, a1), (b0, _b1) in zip(xs, xs[1:], strict=False):
        assert a1 - b0 >= min(overlap, a1 - a0), "neighbouring tiles must overlap"


def test_tiled_equals_untiled_when_the_model_is_local():
    image = _photo(300, 420, seed=3)
    run, calls = _nearest(2)
    whole = sp.recover(image, 2, run, tile_pixels=10_000_000, overlap=32)
    tiled = sp.recover(image, 2, run, tile_pixels=256 * 256, overlap=32)
    assert len(calls) > 2
    np.testing.assert_array_equal(tiled, whole)


def test_tile_disagreement_is_feathered_not_a_step():
    """A generative model draws each tile a little differently. Where two tiles meet, the
    blend must ramp across the overlap instead of jumping at one column (a visible seam)."""
    image = np.full((128, 384, 3), 100, np.uint8)
    offsets = iter(range(0, 1000, 40))

    def drifting(tile: np.ndarray) -> np.ndarray:
        up = np.repeat(np.repeat(tile, 2, 0), 2, 1).astype(np.int16) + next(offsets)
        return np.clip(up, 0, 255).astype(np.uint8)

    overlap = 64
    out = sp.recover(image, 2, drifting, tile_pixels=256 * 256, overlap=overlap).astype(float)
    row = out[out.shape[0] // 2, :, 0]
    steps = np.abs(np.diff(row))
    # Neighbouring tiles differ by 40 levels; spread over >= 64 output columns that is < 1/column.
    assert steps.max() <= 40 / overlap * 2 + 1
    assert row[-1] - row[0] >= 40  # the drift is still there, just without an edge


def test_seam_score_finds_a_hard_edge_and_passes_a_feathered_one():
    flat = np.full((64, 256, 3), 120, np.uint8)
    hard = flat.copy()
    hard[:, 128:] += 30
    assert sp.seam_score(hard, [128], axis=1) > 10
    ramp = flat.astype(float)
    ramp[:, 96:160] += np.linspace(0, 30, 64)[None, :, None]
    ramp[:, 160:] += 30
    assert sp.seam_score(ramp.astype(np.uint8), [128], axis=1) < 1.5


# ---------------------------------------------------------------- memory gate


def test_mac_below_16_gb_is_refused():
    with pytest.raises(sp.RecoverRefused, match="16 GB"):
        sp.admit("mps", total_bytes=8 * GIB, free_bytes=6 * GIB, output_pixels=2_000_000)


def test_mac_16_gb_runs_in_tiles_that_fit_its_free_memory():
    plan = sp.admit("mps", total_bytes=16 * GIB, free_bytes=10 * GIB, output_pixels=24_000_000)
    assert plan.tile_pixels < 24_000_000
    assert sp.need_bytes("mps", plan.tile_pixels) <= 10 * GIB - sp.MPS_SYSTEM_RESERVE
    busy = sp.admit("mps", total_bytes=16 * GIB, free_bytes=7 * GIB, output_pixels=24_000_000)
    assert busy.tile_pixels < plan.tile_pixels


def test_16_gb_mac_runs_passes_of_at_most_half_a_megapixel():
    """Lane 441 (M1 Pro, 16 GB): a 4 MP result took 420 s in 1.1 MP passes and 186 s in 0.5 MP
    passes (the large passes left ~1.5 GiB and the VAE slowed ~4x per tile); 12 MP in 1.1 MP
    passes swapped past 6.7 GB."""
    for free in (8.5, 10, 14):
        plan = sp.admit(
            "mps", total_bytes=16 * GIB, free_bytes=int(free * GIB), output_pixels=4_000_000
        )
        assert plan.tile_pixels == sp.MPS_16GB_MAX_TILE_PIXELS == 500_000
    # A 0.4 MP result still runs in one pass of its own size.
    small = sp.admit("mps", total_bytes=16 * GIB, free_bytes=10 * GIB, output_pixels=400_000)
    assert small.tile_pixels == 400_000


def test_bigger_macs_keep_the_largest_pass_that_fits():
    plan = sp.admit("mps", total_bytes=32 * GIB, free_bytes=14 * GIB, output_pixels=4_000_000)
    assert plan.tile_pixels > 2_000_000


def test_16_gb_mac_with_a_browser_open_runs_recover():
    """The gate on the M1 Pro with Firefox, Thunderbird and Chrome open (lane 447): psutil said
    4.65 GiB, which refused; what macOS can free without passing the swap ceiling admits."""
    from localsr.core import hardware

    free = hardware.macos_obtainable(
        reclaimable=int(4.74 * GIB),
        app_bytes=int(4.43 * GIB),
        swap_used=int(3.78 * GIB),
        pressure_level=1,
        disk_free=52 * GIB,
    )
    with pytest.raises(sp.RecoverRefused):
        sp.admit("mps", total_bytes=16 * GIB, free_bytes=int(4.65 * GIB), output_pixels=4_000_000)
    plan = sp.admit("mps", total_bytes=16 * GIB, free_bytes=free, output_pixels=4_000_000)
    assert sp.MIN_TILE_PIXELS <= plan.tile_pixels <= sp.MPS_16GB_MAX_TILE_PIXELS
    # Swap at 5.3 GiB with the same apps open: macOS cannot free enough below the ceiling.
    tight = hardware.macos_obtainable(
        reclaimable=int(4.74 * GIB),
        app_bytes=int(4.43 * GIB),
        swap_used=int(5.3 * GIB),
        pressure_level=1,
        disk_free=52 * GIB,
    )
    with pytest.raises(sp.RecoverRefused, match="[Cc]lose"):
        sp.admit("mps", total_bytes=16 * GIB, free_bytes=tight, output_pixels=4_000_000)


def test_mac_gate_reads_what_macos_can_free(monkeypatch):
    from localsr.core import hardware

    monkeypatch.setattr(hardware, "macos_obtainable_memory", lambda: 7 * GIB)
    assert sp.device_memory("mps")[1] == 7 * GIB
    import psutil

    monkeypatch.setattr(hardware, "macos_obtainable_memory", lambda: None)
    available = psutil.virtual_memory().available
    assert abs(sp.device_memory("mps")[1] - available) < GIB


def test_busy_mac_is_refused_with_what_to_do():
    with pytest.raises(sp.RecoverRefused, match="[Cc]lose"):
        sp.admit("mps", total_bytes=16 * GIB, free_bytes=3 * GIB, output_pixels=2_000_000)


@pytest.mark.parametrize("backend", ["cuda", "rocm"])
def test_gpu_floor_and_tile_size(backend):
    with pytest.raises(sp.RecoverRefused):
        sp.admit(backend, total_bytes=4 * GIB, free_bytes=4 * GIB, output_pixels=2_000_000)
    plan = sp.admit(backend, total_bytes=16 * GIB, free_bytes=15 * GIB, output_pixels=2_000_000)
    assert plan.tile_pixels >= 2_000_000  # a 2 MP result fits in one pass on a 16 GB card
    assert sp.need_bytes(backend, plan.tile_pixels) <= 15 * GIB


def test_cpu_and_unknown_devices_are_refused():
    for backend in ("cpu", "directml", "xpu"):
        with pytest.raises(sp.RecoverRefused):
            sp.admit(backend, total_bytes=64 * GIB, free_bytes=64 * GIB, output_pixels=1_000_000)


def test_tile_never_exceeds_the_measured_quality_cap():
    plan = sp.admit("cuda", total_bytes=96 * GIB, free_bytes=96 * GIB, output_pixels=24_000_000)
    assert plan.tile_pixels <= sp.MAX_TILE_PIXELS


# ---------------------------------------------------------------- end to end (fake engine)


def test_recover_photo_admits_loads_once_runs_tiles_and_releases():
    made: list[dict] = []

    class FakeEngine:
        def __init__(self, bundle_dir, device, precision, **kwargs):
            made.append(dict(kwargs, bundle_dir=bundle_dir, device=device, frames=0, closed=False))

        def process_frames(self, frames, **kwargs):
            made[-1]["frames"] += 1
            h, w = frames[0].shape[:2]
            return [np.repeat(np.repeat(frames[0], 4, 0), 4, 1)]

        def close(self):
            made[-1]["closed"] = True

    image = _photo(600, 800)  # 4x -> 7.7 MP; a busy 16 GB Mac admits a smaller pass
    out = sp.recover_photo(
        image,
        4,
        bundle_dir="/b",
        device="mps",
        engine_factory=FakeEngine,
        memory=(16 * GIB, 9 * GIB),
    )
    assert out.shape == (2400, 3200, 3)
    assert len(made) == 1 and made[0]["closed"] and made[0]["frames"] > 1
    assert made[0]["model_id"] == sp.MODEL_ID and made[0]["total_frames"] == 1
    w, h = made[0]["output_size"]
    plan = sp.admit("mps", total_bytes=16 * GIB, free_bytes=9 * GIB, output_pixels=2400 * 3200)
    assert w * h <= plan.tile_pixels


def test_recover_stops_between_passes_once_swap_passes_the_ceiling(monkeypatch):
    """Lane 447: the gate admits from a reading at the start; other apps can keep growing.
    Swap past the ceiling (mac-mem-guard's danger line) stops Recover before the next pass."""
    from localsr.core import hardware

    made: list[dict] = []

    class FakeEngine:
        def __init__(self, bundle_dir, device, precision, **kwargs):
            made.append({"frames": 0, "closed": False})

        def process_frames(self, frames, **kwargs):
            made[-1]["frames"] += 1
            return [np.repeat(np.repeat(frames[0], 4, 0), 4, 1)]

        def close(self):
            made[-1]["closed"] = True

    # The job's own reading before the model loads, then one before each pass.
    readings = iter([4 * GIB, 4 * GIB, 5 * GIB, 6 * GIB + 1])
    monkeypatch.setattr(hardware, "macos_swap_used", lambda: next(readings))
    with pytest.raises(sp.RecoverRefused, match="swap"):
        sp.recover_photo(
            _photo(600, 800),
            4,
            bundle_dir="/b",
            device="mps",
            engine_factory=FakeEngine,
            memory=(16 * GIB, 9 * GIB),
        )
    assert made[0]["frames"] == 2 and made[0]["closed"]


def _counting_engine(made: list[dict]):
    class FakeEngine:
        def __init__(self, bundle_dir, device, precision, **kwargs):
            made.append({"frames": 0, "closed": False})

        def process_frames(self, frames, **kwargs):
            made[-1]["frames"] += 1
            return [np.repeat(np.repeat(frames[0], 2, 0), 2, 1)]

        def close(self):
            made[-1]["closed"] = True

    return FakeEngine


def test_recover_runs_when_swap_was_already_past_the_ceiling_before_it_started(monkeypatch):
    """Bug hunt V6: swap rarely shrinks on macOS, so earlier work can leave it above 6 GiB.
    A job that adds none of it must not be stopped right after loading the model."""
    from localsr.core import hardware

    made: list[dict] = []
    monkeypatch.setattr(hardware, "macos_swap_used", lambda: 7 * GIB)
    out = sp.recover_photo(
        _photo(300, 400),
        2,
        bundle_dir="/b",
        device="mps",
        engine_factory=_counting_engine(made),
        memory=(32 * GIB, 20 * GIB),
    )
    assert out.shape == (600, 800, 3)
    assert made[0]["frames"] >= 1 and made[0]["closed"]


def test_recover_still_stops_when_the_job_grows_swap_from_a_high_start(monkeypatch):
    from localsr.core import hardware

    made: list[dict] = []
    readings = iter([7 * GIB, 7 * GIB, 7 * GIB + sp.SWAP_GROWTH_LIMIT + 1])
    monkeypatch.setattr(hardware, "macos_swap_used", lambda: next(readings))
    with pytest.raises(sp.RecoverRefused, match="swap"):
        sp.recover_photo(
            _photo(600, 800),
            4,
            bundle_dir="/b",
            device="mps",
            engine_factory=_counting_engine(made),
            memory=(16 * GIB, 9 * GIB),
        )
    assert made[0]["frames"] == 1 and made[0]["closed"]


def test_recover_swap_ceiling_scales_with_mac_ram(monkeypatch):
    """M13: 16 GB Macs stop past 6 GiB swap (mac-mem-guard), while 32/64 GB Macs allow
    scaled swap up to 12/24 GiB before stopping between passes."""
    from localsr.core import hardware

    made_32: list[dict] = []
    # Start at 5 GiB, grow to 8 GiB mid-run: past 6 GiB, still well under 32 GB's 12 GiB ceiling.
    readings_32 = iter([5 * GIB, 5 * GIB, 8 * GIB, 8 * GIB, 8 * GIB])
    monkeypatch.setattr(hardware, "macos_swap_used", lambda: next(readings_32, 8 * GIB))
    out = sp.recover_photo(
        _photo(1200, 1200),
        2,
        bundle_dir="/b",
        device="mps",
        engine_factory=_counting_engine(made_32),
        memory=(32 * GIB, 8 * GIB),
    )
    assert out.shape == (2400, 2400, 3) and made_32[0]["frames"] >= 2


def test_recover_photo_refuses_before_loading_anything():
    def never(*_args, **_kwargs):
        raise AssertionError("the model must not load when the gate refuses")

    with pytest.raises(sp.RecoverRefused):
        sp.recover_photo(
            _photo(64, 64),
            4,
            bundle_dir="/b",
            device="mps",
            engine_factory=never,
            memory=(8 * GIB, 6 * GIB),
        )
    with pytest.raises(sp.RecoverRefused, match="3x"):
        sp.recover_photo(
            _photo(64, 64),
            3,
            bundle_dir="/b",
            device="mps",
            engine_factory=never,
            memory=(32 * GIB, 30 * GIB),
        )
