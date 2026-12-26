"""RAW denoise: the Bayer input, the model routing, the fallbacks and the job's step.

The networks are replaced by an identity session, so no model file is needed; what is tested
is everything around them: the demosaic, the matrices, the windows, the conditioning, which model
takes which file, and what a photo gets when the step cannot run.
"""

from __future__ import annotations

import dataclasses
from pathlib import Path

import numpy as np
import pytest
import rawpy
from PIL import Image
from test_raw_develop import COLOUR_MATRIX, scene, write_dng

from localsr.core import raw_denoise, raw_develop
from localsr.core.image_io import RAW_DENOISE_NOT_RAW, ImageManager, _exif_iso
from localsr.core.model_catalog import (
    CATALOG_BY_ID,
    COMING_SOON_BY_ID,
    ModelPurpose,
)


def smooth_scene(height=96, width=128) -> np.ndarray:
    """A noise-free gradient: demosaic methods agree on it, so the identity route can be
    compared with LibRaw's own develop."""
    rows, cols = np.mgrid[0:height, 0:width]
    signal = 400 + 2200 * (cols / width) + 500 * (rows / height)
    return signal.astype(np.uint16)


class IdentitySession:
    """Stands in for an ONNX Runtime session of a TreeNet graph: the window comes back."""

    instances: list[IdentitySession] = []

    def __init__(self, path, sess_options=None, providers=None):
        self.path, self.providers = path, providers
        self.feeds: list[dict] = []
        IdentitySession.instances.append(self)

    def get_inputs(self):
        return [type("Input", (), {"name": "input"}), type("Input", (), {"name": "cond"})]

    def run(self, _outputs, feed):
        self.feeds.append(feed)
        return [feed["input"]]


@pytest.fixture
def identity_network(monkeypatch):
    """Every model opens as an identity session, and any file counts as the catalog's."""
    import onnxruntime

    IdentitySession.instances = []
    monkeypatch.setattr(onnxruntime, "InferenceSession", IdentitySession)
    monkeypatch.setattr(raw_denoise, "verify_file_checksum", lambda *args, **kwargs: True)
    return IdentitySession


@pytest.fixture
def camera_matrix(monkeypatch):
    """The synthetic DNGs carry only LibRaw's finished camera to sRGB matrix (it has no table
    for a camera called "Synth One"); give them the XYZ to camera matrix a real camera has."""
    real = raw_develop.read_raw
    matrix = tuple(tuple(COLOUR_MATRIX[row * 3 : row * 3 + 3]) for row in range(3))

    def read(path, **kw):
        data = real(path, **kw)
        meta = dataclasses.replace(data.meta, xyz_to_camera=matrix)
        return dataclasses.replace(data, meta=meta)

    monkeypatch.setattr(raw_develop, "read_raw", read)


def request(model_id=raw_denoise.BAYER_MODEL, path="model.onnx", **fields):
    return raw_denoise.RawDenoiseRequest(model_id=model_id, model_path=path, **fields)


def ordinary(path, bps=8):
    with rawpy.imread(str(path)) as raw:
        return raw.postprocess(
            use_camera_wb=True,
            use_auto_wb=False,
            output_color=rawpy.ColorSpace.sRGB,
            output_bps=bps,
        )


# --- the demosaic -------------------------------------------------------------------------


def test_demosaic_returns_a_flat_colour_unchanged_and_a_linear_ramp_exactly():
    height, width = 40, 52
    mosaic = np.empty((height, width), dtype=np.float32)
    colour = (0.2, 0.5, 0.8)
    mosaic[0::2, 0::2], mosaic[0::2, 1::2] = colour[0], colour[1]
    mosaic[1::2, 0::2], mosaic[1::2, 1::2] = colour[1], colour[2]
    rgb = raw_denoise.demosaic_malvar(mosaic)
    assert rgb.shape == (height, width, 3) and rgb.dtype == np.float32
    assert np.abs(rgb - np.array(colour, dtype=np.float32)).max() < 1e-6

    rows, cols = np.mgrid[0:height, 0:width].astype(np.float32)
    channels = (0.01 * cols + 0.5, 0.007 * rows + 0.1, 0.004 * (rows + cols) + 0.2)
    ramp = np.empty_like(mosaic)
    ramp[0::2, 0::2], ramp[0::2, 1::2] = channels[0][0::2, 0::2], channels[1][0::2, 1::2]
    ramp[1::2, 0::2], ramp[1::2, 1::2] = channels[1][1::2, 0::2], channels[2][1::2, 1::2]
    result = raw_denoise.demosaic_malvar(ramp)
    for index, truth in enumerate(channels):
        assert np.abs(result[3:-3, 3:-3, index] - truth[3:-3, 3:-3]).max() < 1e-5


def test_demosaic_equals_the_published_filters_including_across_row_bands():
    import cv2

    rng = np.random.default_rng(2)
    height, width = 1100, 70  # more than two bands of 512 rows
    mosaic = rng.random((height, width), dtype=np.float32)

    def filtered(kernel):
        return cv2.filter2D(
            mosaic, -1, np.array(kernel, np.float32) / 8, borderType=cv2.BORDER_REFLECT_101
        )

    g_rb = filtered(
        [[0, 0, -1, 0, 0], [0, 0, 2, 0, 0], [-1, 2, 4, 2, -1], [0, 0, 2, 0, 0], [0, 0, -1, 0, 0]]
    )
    sides = filtered(
        [
            [0, 0, 0.5, 0, 0],
            [0, -1, 0, -1, 0],
            [-1, 4, 5, 4, -1],
            [0, -1, 0, -1, 0],
            [0, 0, 0.5, 0, 0],
        ]
    )
    above = filtered(
        [
            [0, 0, -1, 0, 0],
            [0, -1, 4, -1, 0],
            [0.5, 0, 5, 0, 0.5],
            [0, -1, 4, -1, 0],
            [0, 0, -1, 0, 0],
        ]
    )
    both = filtered(
        [
            [0, 0, -1.5, 0, 0],
            [0, 2, 0, 2, 0],
            [-1.5, 0, 6, 0, -1.5],
            [0, 2, 0, 2, 0],
            [0, 0, -1.5, 0, 0],
        ]
    )
    r, g1 = (slice(0, None, 2), slice(0, None, 2)), (slice(0, None, 2), slice(1, None, 2))
    g2, b = (slice(1, None, 2), slice(0, None, 2)), (slice(1, None, 2), slice(1, None, 2))
    expected = np.zeros((height, width, 3), dtype=np.float32)
    expected[r + (0,)] = mosaic[r]
    expected[g1 + (1,)], expected[g2 + (1,)] = mosaic[g1], mosaic[g2]
    expected[b + (2,)] = mosaic[b]
    expected[r + (1,)], expected[b + (1,)] = g_rb[r], g_rb[b]
    expected[g1 + (0,)], expected[g2 + (0,)], expected[b + (0,)] = sides[g1], above[g2], both[b]
    expected[g1 + (2,)], expected[g2 + (2,)], expected[r + (2,)] = above[g1], sides[g2], both[r]
    assert np.abs(raw_denoise.demosaic_malvar(mosaic) - expected).max() < 1e-5


def test_demosaic_needs_an_even_mosaic():
    with pytest.raises(ValueError, match="even"):
        raw_denoise.demosaic_malvar(np.zeros((5, 6), dtype=np.float32))


# --- the input and the output of the Bayer networks ---------------------------------------


@pytest.mark.parametrize(
    ("cfa", "origin"), [((0, 1, 1, 2), (0, 0)), ((1, 2, 0, 1), (1, 0)), ((2, 1, 1, 0), (1, 1))]
)
def test_bayer_input_is_rec2020_in_range_and_names_where_it_starts(
    tmp_path, cfa, origin, camera_matrix
):
    path = tmp_path / "layout.dng"
    write_dng(path, scene(34, 36), cfa=cfa)
    picture, found = raw_denoise.bayer_input(raw_develop.read_raw(str(path)))
    assert found == origin
    assert picture.dtype == np.float16 and picture.shape[2] == 3
    assert picture.shape[0] % 2 == 0 and picture.shape[1] % 2 == 0
    assert 34 - 1 - origin[0] <= picture.shape[0] <= 34 - origin[0]
    assert float(picture.min()) >= 0.0 and float(picture.max()) <= 1.0


def test_the_network_output_returns_to_camera_rgb_and_pads_to_the_visible_size():
    xyz_to_camera = np.array(COLOUR_MATRIX).reshape(3, 3)
    camera = np.random.default_rng(4).random((20, 24, 3)).astype(np.float32) * 0.8
    in_rec2020 = (camera @ raw_denoise.rec2020_from_camera(xyz_to_camera).T).astype(np.float16)
    back = raw_denoise.camera_from_output(in_rec2020.copy(), xyz_to_camera, (21, 25), (1, 0))
    assert back.shape == (21, 25, 3)
    assert np.abs(back[1:21, 0:24].astype(np.float32) - camera).max() < 3e-3
    # The row and column the mosaic crop dropped repeat the nearest picture row and column.
    assert np.array_equal(back[0], back[1]) and np.array_equal(back[:, 24], back[:, 23])


def test_a_file_without_any_colour_matrix_cannot_be_read(tmp_path):
    path = tmp_path / "nomatrix.dng"
    write_dng(path, scene(), matrix=False)
    with pytest.raises(ValueError, match="colour matrix"):
        raw_develop.read_raw(str(path))


def test_a_matrix_less_description_is_refused_before_the_network(tmp_path, identity_network):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    data = raw_develop.read_raw(str(path))
    bare = raw_develop.RawData(
        meta=dataclasses.replace(data.meta, xyz_to_camera=None),
        mosaic=data.mosaic,
        colours=data.colours,
    )
    with pytest.raises(raw_denoise.Unavailable, match="colour matrix"):
        raw_denoise.bayer_input(bare)


# --- the whole route with an identity network ---------------------------------------------


def test_a_bayer_photo_through_an_identity_network_looks_like_the_ordinary_develop(
    tmp_path, identity_network, camera_matrix
):
    path = tmp_path / "smooth.dng"
    write_dng(path, smooth_scene())
    result = raw_denoise.develop(str(path), request(iso=800), output_bps=8)
    reference = ordinary(path)
    assert result.shape == reference.shape and result.dtype == np.uint8
    difference = np.abs(result.astype(np.int16) - reference.astype(np.int16))
    # The only difference is the demosaic (Malvar against LibRaw's AHD) and float16 rounding.
    assert difference.mean() < 1.5
    # The synthetic camera's colours are far outside Rec.2020, where the network's input is
    # clipped to [0, 1], so the worst pixels move more than a real camera's would.
    assert np.percentile(difference[8:-8, 8:-8], 99) <= 12
    wide = raw_denoise.develop(str(path), request(), output_bps=16)
    assert wide.dtype == np.uint16 and wide.shape == reference.shape


@pytest.mark.parametrize("cfa", [(1, 2, 0, 1), (2, 1, 1, 0), (1, 0, 2, 1)])
def test_the_result_has_the_ordinary_develops_size_whatever_the_layout(
    tmp_path, identity_network, camera_matrix, cfa
):
    path = tmp_path / "layout.dng"
    write_dng(path, scene(34, 36), cfa=cfa)
    assert raw_denoise.develop(str(path), request()).shape == ordinary(path).shape


def test_the_network_gets_the_iso_and_the_middle_value_when_there_is_none(
    tmp_path, identity_network, camera_matrix
):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    expected = {None: raw_denoise.MIDDLE_ISO / 6400.0, 12800: 2.0, 10**7: 65535 / 6400.0}
    for iso, value in expected.items():
        identity_network.instances.clear()
        raw_denoise.develop(str(path), request(iso=iso))
        (session,) = identity_network.instances
        assert session.providers == raw_denoise._onnx_providers()
        assert float(session.feeds[0]["cond"][0, 0]) == pytest.approx(value, rel=1e-3)
        assert session.feeds[0]["input"].dtype == np.float16
        assert session.feeds[0]["input"].shape == (1, 3, 256, 256)


def test_windows_report_their_progress_and_a_stop_ends_the_step(
    tmp_path, identity_network, camera_matrix
):
    path = tmp_path / "scene.dng"
    write_dng(path, scene(300, 400))
    seen: list[tuple[int, int]] = []
    raw_denoise.develop(str(path), request(progress=lambda done, total: seen.append((done, total))))
    total = raw_denoise.window_count(300, 400)
    assert seen[-1] == (total, total) and len(seen) == total
    with pytest.raises(InterruptedError):
        raw_denoise.develop(str(path), request(should_stop=lambda: True))


# --- which model takes which file ---------------------------------------------------------


def fake_file(monkeypatch, cfa: str, width=64, height=48):
    """`read_raw` and `linear_camera_rgb` describing a file of the given layout."""
    meta = raw_develop.RawMeta(
        cfa=cfa,
        pattern=((0, 1), (3, 2)),
        black=(0.0,) * 4,
        white=1.0,
        camera_wb=(2.0, 1.0, 1.5),
        camera_to_srgb=((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
        xyz_to_camera=((0.8, -0.2, -0.05), (-0.3, 1.1, 0.15), (-0.05, 0.1, 0.65)),
        flip=0,
        width=width,
        height=height,
    )
    data = raw_develop.RawData(
        meta=meta,
        mosaic=np.zeros((height, width), dtype=np.uint16),
        colours=np.zeros((height, width), dtype=np.uint8),
    )
    monkeypatch.setattr(raw_develop, "read_raw", lambda path, **kw: data)
    camera = np.full((height, width, 3), 0.2, dtype=np.float32)
    monkeypatch.setattr(raw_develop, "linear_camera_rgb", lambda path, **kw: (camera.copy(), meta))
    return meta


def test_a_bayer_file_runs_treenet_shadowweightedl1_with_its_conditioning(
    tmp_path, monkeypatch, identity_network
):
    # Quick and Best tick the same model (RAW_DENOISE_MODEL in fixRows.ts).
    fake_file(monkeypatch, "bayer")
    model = CATALOG_BY_ID[raw_denoise.BAYER_MODEL]
    assert model.download_url.endswith("/ShadowWeightedL1.onnx")
    treenet = tmp_path / model.filename
    beside = tmp_path / CATALOG_BY_ID[raw_denoise.XTRANS_MODEL].filename
    treenet.write_bytes(b"x")
    beside.write_bytes(b"x")
    picture = raw_denoise.develop("x.nef", request(path=str(treenet), iso=6400))
    (session,) = identity_network.instances
    assert Path(session.path) == treenet
    assert float(session.feeds[0]["cond"][0, 0]) == 1.0
    assert picture.shape == (48, 64, 3)


def test_an_x_trans_file_uses_the_x_trans_model_beside_the_chosen_one_without_conditioning(
    tmp_path, monkeypatch, identity_network
):
    fake_file(monkeypatch, "xtrans")
    treenet = tmp_path / CATALOG_BY_ID[raw_denoise.BAYER_MODEL].filename
    beside = tmp_path / CATALOG_BY_ID[raw_denoise.XTRANS_MODEL].filename
    treenet.write_bytes(b"x")
    beside.write_bytes(b"x")
    picture = raw_denoise.develop("x.raf", request(path=str(treenet), iso=6400))
    (session,) = identity_network.instances
    assert Path(session.path) == beside
    assert float(session.feeds[0]["cond"][0, 0]) == 0.0
    assert picture.shape == (48, 64, 3)
    # Chosen directly, the X-Trans model is the one used.
    identity_network.instances.clear()
    raw_denoise.develop("x.raf", request(raw_denoise.XTRANS_MODEL, str(beside)))
    assert Path(identity_network.instances[0].path) == beside


def test_an_x_trans_file_without_the_x_trans_model_says_so(tmp_path, monkeypatch, identity_network):
    fake_file(monkeypatch, "xtrans")
    with pytest.raises(raw_denoise.Unavailable, match="TreeNet X-Trans is not installed"):
        raw_denoise.develop("x.raf", request(path=str(tmp_path / "treenet.onnx")))


def test_the_x_trans_model_does_not_take_a_bayer_file(tmp_path, monkeypatch, identity_network):
    fake_file(monkeypatch, "bayer")
    with pytest.raises(raw_denoise.Unavailable, match="X-Trans"):
        raw_denoise.develop("x.dng", request(raw_denoise.XTRANS_MODEL))


def test_another_sensor_layout_and_a_huge_photo_are_left_to_the_ordinary_develop(
    tmp_path, monkeypatch, identity_network
):
    fake_file(monkeypatch, "other")
    with pytest.raises(raw_denoise.Unavailable, match="layout"):
        raw_denoise.develop("x.dng", request())
    fake_file(monkeypatch, "bayer", width=64, height=48)
    monkeypatch.setattr(raw_denoise, "MAX_PIXELS", 64 * 48 - 1)
    with pytest.raises(raw_denoise.Unavailable, match="megapixels"):
        raw_denoise.develop("x.dng", request())


def test_without_onnx_runtime_the_step_is_unavailable(monkeypatch):
    monkeypatch.setattr(raw_denoise, "has_onnxruntime", lambda: False)
    with pytest.raises(raw_denoise.Unavailable, match="ONNX Runtime"):
        raw_denoise.develop("x.dng", request())


def test_only_the_catalogs_own_intact_file_is_opened(tmp_path):
    with pytest.raises(ValueError, match="cannot use"):
        raw_denoise.verified_model_path("cidnet_lowlight", str(tmp_path / "a.onnx"))
    with pytest.raises(ValueError, match="integrity"):
        raw_denoise.verified_model_path(raw_denoise.BAYER_MODEL, str(tmp_path / "missing.onnx"))


def test_the_treenet_models_do_not_collide_with_localsrs_own_raw_stand_ins():
    # "LocalSR RAW Bayer" and "LocalSR RAW X-Trans" are coming-soon entries of another kind.
    stand_ins = [
        COMING_SOON_BY_ID[key] for key in ("localsr_raw_bayer_x1", "localsr_raw_xtrans_x1")
    ]
    treenet = [CATALOG_BY_ID[raw_denoise.BAYER_MODEL], CATALOG_BY_ID[raw_denoise.XTRANS_MODEL]]
    for ours in stand_ins:
        assert ours.purposes == (ModelPurpose.RAW,) and ours.stage_kind == "raw"
        for theirs in treenet:
            assert theirs.stage_kind == "rawdenoise"
            assert ours.model_id != theirs.model_id
            assert ours.display_name != theirs.display_name and ours.role != theirs.role


# --- what the photo gets when the step cannot run ------------------------------------------


def load(source, **fields):
    manager = ImageManager()
    image = manager.load(str(source), bit_depth=8, raw_denoise=request(**fields))
    return manager, image


def test_a_raw_photo_the_step_cannot_take_is_developed_the_ordinary_way_and_says_why(
    tmp_path, monkeypatch
):
    path = tmp_path / "nomatrix.dng"
    write_dng(path, scene(), matrix=False)
    manager, image = load(path)
    plain = ImageManager().load(str(path), bit_depth=8)
    assert np.array_equal(image["tensor"].numpy(), plain["tensor"].numpy())
    assert any(
        "RAW denoise was not applied" in note and "colour matrix" in note for note in manager.notes
    )


def test_a_model_that_cannot_run_falls_back_with_its_first_line(tmp_path):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    manager, image = load(path, path=str(tmp_path / "not-installed.onnx"))
    assert image["tensor"].shape[0] == 3
    assert any("could not run" in note and "integrity check" in note for note in manager.notes)


def test_a_verified_graph_onnxruntime_cannot_open_falls_back(tmp_path, monkeypatch, camera_matrix):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    graph = tmp_path / "invalid.onnx"
    graph.write_bytes(b"not an ONNX graph")
    monkeypatch.setattr(raw_denoise, "verify_file_checksum", lambda *args, **kwargs: True)

    manager, image = load(path, path=str(graph))

    plain = ImageManager().load(str(path), bit_depth=8)
    assert np.array_equal(image["tensor"].numpy(), plain["tensor"].numpy())
    assert any("RAW denoise was not applied" in note for note in manager.notes)


def test_a_photo_that_is_not_raw_is_left_alone_and_the_job_says_so(tmp_path):
    path = tmp_path / "plain.png"
    Image.fromarray(np.full((10, 12, 3), 99, dtype=np.uint8)).save(path)
    manager, image = load(path)
    assert RAW_DENOISE_NOT_RAW in manager.notes
    assert image["tensor"].shape[-2:] == (10, 12)
    assert ImageManager().load(str(path))["tensor"].shape == image["tensor"].shape
    assert RAW_DENOISE_NOT_RAW not in ImageManager().notes


def test_the_denoised_picture_is_what_the_loader_returns_and_a_stop_is_not_swallowed(
    tmp_path, monkeypatch, identity_network, camera_matrix
):
    path = tmp_path / "scene.dng"
    write_dng(path, smooth_scene())
    manager, image = load(path, iso=1600)
    assert not [note for note in manager.notes if "RAW denoise" in note]
    assert identity_network.instances and image["tensor"].shape == (3, 96, 128)
    with pytest.raises(InterruptedError):
        load(path, should_stop=lambda: True)


def test_the_iso_comes_from_the_files_exif_unless_the_job_sets_one(
    tmp_path, monkeypatch, identity_network, camera_matrix
):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    manager = ImageManager()
    manager._raw_denoise = request()
    manager._exif_iso = 12800
    manager._develop(str(path))
    assert float(identity_network.instances[-1].feeds[0]["cond"][0, 0]) == 2.0
    manager._raw_denoise = request(iso=3200)
    manager._develop(str(path))
    assert float(identity_network.instances[-1].feeds[0]["cond"][0, 0]) == 0.5


def test_exif_iso_reads_the_exif_block_and_gives_none_when_it_is_missing():
    class Exif:
        def __init__(self, block):
            self.block = block

        def get_ifd(self, tag):
            assert tag == 0x8769
            return self.block

    assert _exif_iso(Exif({0x8827: 6400})) == 6400
    assert _exif_iso(Exif({0x8827: (800, 0)})) == 800
    assert _exif_iso(Exif({})) is None
    assert _exif_iso(Exif({0x8827: 0})) is None
    assert _exif_iso(object()) is None


# --- the step in the registry and in a job -------------------------------------------------


def test_the_step_is_registered_first_in_its_phase_with_the_task_the_models_serve():
    from localsr.core import steps

    step = steps.STEPS_BY_ID["raw_denoise"]
    assert step.model_task == "rawdenoise" and step.needs_model and not step.dev_only
    assert step.media == ("image",) and step.required_feature == "image_raw_denoise"
    assert steps.is_step_stage(step) and steps.is_model_step_stage(step)
    order = {entry.id: (steps.PHASES.index(entry.phase), entry.order) for entry in steps.STEPS}
    for later in ("remove", "repair", "dereflect", "lowlight", "remove_background", "noise"):
        assert order["raw_denoise"] < order[later]
    assert steps.validate_step_params(step, {"iso": 6400}) == {"iso": 6400}
    for bad in ({"iso": 0}, {"iso": 1_000_001}, {"iso": "fast"}, {"gain": 3}):
        with pytest.raises(ValueError):
            steps.validate_step_params(step, bad)
    assert steps.resolved_step_params("raw_denoise", {}) == {"iso": None}


def test_the_engine_lists_the_step_without_a_developer_flag_and_only_with_onnx_runtime(
    monkeypatch,
):
    from localsr.core import repair
    from localsr.worker.server import _engine_features

    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    assert raw_denoise.FEATURE in _engine_features()
    monkeypatch.setattr(repair, "has_onnxruntime", lambda: False)
    assert raw_denoise.FEATURE not in _engine_features()


def _raw_stage(tmp_path, model_id=raw_denoise.BAYER_MODEL, **params):
    return {
        "kind": "raw_denoise",
        "step": "raw_denoise",
        "model_id": model_id,
        "model_path": str(tmp_path / "treenet.onnx"),
        "params": params,
    }


def test_a_job_hands_the_step_to_the_decode_and_runs_the_rest(tmp_path, monkeypatch):
    from test_model_steps import _job, _run_fake

    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    path = tmp_path / "input.dng"
    write_dng(path, scene(40, 48))
    requests: list[raw_denoise.RawDenoiseRequest] = []
    marker = np.full((40, 48, 3), 123, dtype=np.uint8)

    def develop(file, asked, *, output_bps=8, source_bytes=None):
        requests.append(asked)
        asked.progress(1, 2)
        asked.progress(2, 2)
        assert asked.should_stop() is False
        return marker

    monkeypatch.setattr(raw_denoise, "develop", develop)
    data = _job(tmp_path, [_raw_stage(tmp_path, iso=1600)], output_scale=1)
    data["image_path"] = str(path)
    _run_fake(tmp_path, data)
    (asked,) = requests
    assert (asked.model_id, asked.iso) == (raw_denoise.BAYER_MODEL, 1600)
    saved = np.asarray(Image.open(tmp_path / "output.png").convert("RGB"))
    assert saved.shape == (40, 48, 3) and int(saved.mean()) == 123


def _raw_timings(tmp_path, monkeypatch, develop) -> list[dict]:
    """The `timing` of the RAW denoise stage's `stage_completed`, from a job on a 40 x 48 DNG
    whose RAW develop is ``develop``."""
    import json

    from test_model_steps import _job, _run_fake

    from localsr.protocol.messages import StageCompleted
    from localsr.worker import server as server_module

    messages: list = []
    monkeypatch.setattr(server_module, "send_message", messages.append)
    monkeypatch.setattr(raw_denoise, "develop", develop)
    path = tmp_path / "input.dng"
    write_dng(path, scene(40, 48))
    data = _job(tmp_path, [_raw_stage(tmp_path)], output_scale=1)
    data["image_path"] = str(path)
    _run_fake(tmp_path, data)
    done = [
        json.loads(message.to_json())["data"]
        for message in messages
        if isinstance(message, StageCompleted) and message.step == "raw_denoise"
    ]
    assert len(done) == 1
    return [item["timing"] for item in done if "timing" in item]


def test_the_steps_speed_is_learnt_per_megapixel_of_the_photo(tmp_path, monkeypatch):
    import time

    def develop(file, asked, *, output_bps=8, source_bytes=None):
        asked.progress(1, 1)
        time.sleep(0.1)
        return np.full((40, 48, 3), 90, dtype=np.uint8)

    (timing,) = _raw_timings(tmp_path, monkeypatch, develop)
    assert timing["unit"] == "out_mp"
    assert timing["units"] == pytest.approx(40 * 48 / 1e6)
    # Windows' clock ticks in ~16 ms steps: a 0.1 s sleep can read as 0.094 s.
    assert timing["seconds"] >= 0.08


def test_a_photo_the_step_did_not_run_on_teaches_no_speed(tmp_path, monkeypatch):
    import time

    def develop(file, asked, *, output_bps=8, source_bytes=None):
        time.sleep(0.1)
        raise raw_denoise.Unavailable("This camera's colour matrix is not known to LocalSR.")

    assert _raw_timings(tmp_path, monkeypatch, develop) == []


def test_only_the_load_that_asks_for_the_step_runs_it(tmp_path, monkeypatch):
    path = tmp_path / "scene.dng"
    write_dng(path, scene())
    asked: list[str] = []

    def develop(file, request, *, output_bps=8, source_bytes=None):
        asked.append(file)
        return np.full((48, 64, 3), 50, dtype=np.uint8)

    monkeypatch.setattr(raw_denoise, "develop", develop)
    manager = ImageManager()
    manager.load(str(path), raw_denoise=request())
    assert len(asked) == 1
    # The same manager opening the photo again, or for its pixels, develops it as before.
    manager.load(str(path))
    manager.load_pixels(str(path))
    assert len(asked) == 1


def test_the_step_reads_the_bytes_the_job_checked_not_the_path_again(tmp_path, monkeypatch):
    from localsr.core.output_publish import file_identity_of_open_file

    path = tmp_path.resolve() / "scene.dng"
    write_dng(path, scene())
    seen: list[bytes | None] = []

    def develop(file, request, *, output_bps=8, source_bytes=None):
        seen.append(source_bytes)
        return np.full((48, 64, 3), 50, dtype=np.uint8)

    with open(path, "rb") as handle:
        expected_id = file_identity_of_open_file(handle)

    monkeypatch.setattr(raw_denoise, "develop", develop)
    ImageManager().load(
        str(path),
        raw_denoise=request(),
        expected_source_file_identity=expected_id,
    )
    assert seen == [path.read_bytes()]


def test_the_step_verifies_source_file_identity_on_windows_handle_path(tmp_path, monkeypatch):
    """Exercise the Windows volume_serial/file_index identity path without needing a Windows host."""
    import os
    import sys
    from types import SimpleNamespace

    from localsr.core import output_publish

    volume_serial = 0x1234ABCD
    file_index = (0x0000_0007 << 32) | 0x0000_0042
    fake_info = SimpleNamespace(
        dwFileAttributes=0x80,
        nNumberOfLinks=1,
        dwVolumeSerialNumber=volume_serial,
        nFileIndexHigh=file_index >> 32,
        nFileIndexLow=file_index & 0xFFFF_FFFF,
    )
    opened_paths: dict[int, Path] = {}
    next_handle = 100

    class _WinOS:
        name = "nt"
        O_BINARY = 0

        def __getattr__(self, attr):
            return getattr(os, attr)

    class _FakeKernel32:
        def CloseHandle(self, _handle):
            return 1

    fake_msvcrt = SimpleNamespace(
        get_osfhandle=lambda fd: fd,
        open_osfhandle=lambda handle_val, _flags: os.open(opened_paths[handle_val], os.O_RDONLY),
    )

    def fake_open_verified_windows_dir(directory, expected=None, label="Output directory"):
        return SimpleNamespace(value=1, directory=directory), {
            "volume_serial": volume_serial,
            "file_index": 1,
        }

    def fake_nt_create_relative(parent_handle, leaf, *_args):
        nonlocal next_handle
        next_handle += 1
        opened_paths[next_handle] = Path(parent_handle.directory) / leaf
        return 0, SimpleNamespace(value=next_handle)

    monkeypatch.setattr(output_publish, "os", _WinOS())
    monkeypatch.setattr(output_publish.sys, "platform", "win32")
    monkeypatch.setitem(sys.modules, "msvcrt", fake_msvcrt)
    monkeypatch.setattr(
        output_publish,
        "_win_nt_helpers",
        lambda: (None, _FakeKernel32(), None, None, None, None, None),
    )
    monkeypatch.setattr(
        output_publish, "_open_verified_windows_dir", fake_open_verified_windows_dir
    )
    monkeypatch.setattr(output_publish, "_win_nt_create_relative", fake_nt_create_relative)
    monkeypatch.setattr(output_publish, "_win_file_info", lambda *_args: fake_info)

    test_the_step_reads_the_bytes_the_job_checked_not_the_path_again(tmp_path, monkeypatch)

    path = tmp_path.resolve() / "scene.dng"
    with open(path, "rb") as handle:
        win_id = output_publish.file_identity_of_open_file(handle)
    assert win_id == {"volume_serial": volume_serial, "file_index": file_index}
    with pytest.raises(PermissionError, match="changed"):
        ImageManager().load(
            str(path),
            raw_denoise=request(),
            expected_source_file_identity={
                "volume_serial": volume_serial,
                "file_index": file_index + 1,
            },
        )


def test_the_preview_patch_skips_the_step_and_says_when_it_shows():
    from localsr.core.pipeline import PipelineStage
    from localsr.worker.patch_preview import RAW_DENOISE_NOTE, PatchRunner

    stage = PipelineStage(
        kind="raw_denoise",
        model_id=raw_denoise.BAYER_MODEL,
        model_path="model.onnx",
        step_id="raw_denoise",
    )
    assert PatchRunner._skip_reason(stage) == RAW_DENOISE_NOTE
    assert "after Start" in RAW_DENOISE_NOTE


def test_a_release_engine_takes_the_stage_and_loads_no_model_for_it(monkeypatch):
    monkeypatch.delenv("LOCALSR_DEV_STEPS", raising=False)
    from localsr.core.pipeline import resolve_image_pipeline
    from localsr.worker.image_job import _engine_model

    pipeline = resolve_image_pipeline(
        raw_stages=[
            {
                "kind": "raw_denoise",
                "step": "raw_denoise",
                "model_id": raw_denoise.BAYER_MODEL,
                "model_path": "treenet.onnx",
                "params": {"iso": 400},
            }
        ],
        model_path="",
        output_scale=1,
    )
    (stage,) = pipeline.preprocess_stages
    assert stage.step_id == "raw_denoise" and stage.params == {"iso": 400}
    assert not _engine_model(stage)


def test_raw_denoise_marks_linear_dng_and_four_colour_dng_unavailable(tmp_path, identity_network):
    import tifffile

    treenet = tmp_path / CATALOG_BY_ID[raw_denoise.BAYER_MODEL].filename
    treenet.write_bytes(b"x")

    linear_dng = tmp_path / "linear.dng"
    tifffile.imwrite(
        linear_dng,
        np.full((32, 48, 3), 12000, dtype=np.uint16),
        photometric=34892,
        planarconfig="contig",
        extratags=[
            (50706, "B", 4, (1, 4, 0, 0), True),
            (50717, "I", 3, (65535, 65535, 65535), True),
        ],
        compression=None,
    )
    with pytest.raises(raw_denoise.Unavailable):
        raw_denoise.develop(str(linear_dng), request(path=str(treenet)))

    rgbe = tmp_path / "rgbe.dng"
    cm4 = [0.8, -0.2, -0.05, -0.3, 1.1, 0.15, -0.05, 0.1, 0.65, -0.1, 0.8, 0.2]
    rats = tuple(v for x in cm4 for v in (int(round(x * 10000)), 10000))
    tifffile.imwrite(
        rgbe,
        np.full((64, 64), 1000, dtype=np.uint16),
        photometric=32803,
        extratags=[
            (271, "s", 0, "Sony", True),
            (272, "s", 0, "DSC-F828", True),
            (50706, "B", 4, (1, 4, 0, 0), True),
            (33421, "H", 2, (2, 2), True),
            (33422, "B", 4, (0, 1, 3, 2), True),
            (50710, "B", 4, (0, 1, 2, 6), True),
            (50711, "H", 1, 1, True),
            (50714, "H", 1, 64, True),
            (50717, "H", 1, 4095, True),
            (50721, 10, 12, rats, True),
        ],
        compression=None,
        metadata=None,
    )
    with pytest.raises(raw_denoise.Unavailable, match="layout"):
        raw_denoise.develop(str(rgbe), request(path=str(treenet)))
