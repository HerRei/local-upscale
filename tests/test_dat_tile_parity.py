"""DAT output must match the upstream network run on the same pixels.

DAT's channel attention pools over the whole input and its 8x32 attention windows start at the
input's corner, so every output pixel depends on everything the tile holds. Mirroring extra
pixels around a tile at the picture's edge therefore changed the whole tile, not just the
border band (4xBHI DAT2: 42 dB against a plain FP32 run, compare-1221 C3). Edge tiles now stop
at the picture's edge, as the upstream code and a plain tile loop do.
"""

from __future__ import annotations

import threading

import numpy as np
import pytest
import torch
from PIL import Image

from localsr.core.image_io import ImageManager
from localsr.core.inference import InferenceEngine
from localsr.core.model_adapter import ModelAdapter


@pytest.fixture(scope="module")
def dat_checkpoint(tmp_path_factory):
    from spandrel.architectures.DAT import DAT

    torch.manual_seed(406)
    model = DAT(
        upscale=2,
        in_chans=3,
        img_size=64,
        img_range=1.0,
        split_size=[8, 32],  # DAT2's windows
        depth=[2, 2],
        embed_dim=24,
        num_heads=[2, 2],
        expansion_factor=2.0,
        resi_connection="1conv",
    ).eval()
    path = tmp_path_factory.mktemp("dat_parity") / "dat_x2.pth"
    torch.save(model.state_dict(), path)
    return str(path)


@pytest.fixture(scope="module")
def picture(tmp_path_factory):
    rng = np.random.default_rng(406)
    base = rng.integers(0, 256, size=(10, 14, 3), dtype=np.uint8)
    pixels = np.array(Image.fromarray(base).resize((56, 40), Image.BICUBIC))
    path = tmp_path_factory.mktemp("dat_parity_in") / "in.png"
    Image.fromarray(pixels).save(path)
    return str(path), pixels


def _reference_net(checkpoint):
    from spandrel import ModelLoader

    return ModelLoader().load_from_file(checkpoint).model.eval()


def _to_u8(output: torch.Tensor) -> np.ndarray:
    return output.clamp(0, 1).mul(255).round().byte()[0].permute(1, 2, 0).numpy()


def _plain_tiles(net, pixels: np.ndarray, tile: int, halo: int, scale: int) -> np.ndarray:
    """The upstream network over a plain overlapping tile loop, no padding at the edges."""
    h, w, _ = pixels.shape
    out = np.empty((h * scale, w * scale, 3), dtype=np.uint8)
    source = torch.from_numpy(pixels).permute(2, 0, 1).float().div(255.0)
    for y in range(0, h, tile):
        for x in range(0, w, tile):
            y0, x0 = max(0, y - halo), max(0, x - halo)
            y1, x1 = min(h, y + tile + halo), min(w, x + tile + halo)
            with torch.inference_mode():
                result = _to_u8(net(source[:, y0:y1, x0:x1].unsqueeze(0)))
            top, left = (y - y0) * scale, (x - x0) * scale
            th, tw = (min(h, y + tile) - y) * scale, (min(w, x + tile) - x) * scale
            out[y * scale : y * scale + th, x * scale : x * scale + tw] = result[
                top : top + th, left : left + tw
            ]
    return out


def _localsr(checkpoint, path, tile, halo) -> np.ndarray:
    adapter = ModelAdapter(allow_unverified_checkpoints=True)
    info = adapter.inspect(checkpoint)
    assert info.architecture == "DAT"
    engine = InferenceEngine(adapter)
    writer = engine.process_image(
        img_data=ImageManager().load(path),
        model_info=info,
        model_path=checkpoint,
        device_str="cpu",
        precision_str="fp32",
        tile_size=tile,
        halo=halo,
        cancel_event=threading.Event(),
        progress_callback=lambda *_: None,
        safe_memory=False,
    )
    try:
        return np.asarray(writer.get_array()).transpose(1, 2, 0).copy()
    finally:
        writer.cleanup()


def _max_diff(a: np.ndarray, b: np.ndarray) -> int:
    assert a.shape == b.shape
    return int(np.abs(a.astype(np.int16) - b.astype(np.int16)).max())


def test_dat_single_tile_matches_the_whole_picture_run(dat_checkpoint, picture):
    path, pixels = picture
    net = _reference_net(dat_checkpoint)
    with torch.inference_mode():
        whole = _to_u8(net(torch.from_numpy(pixels).permute(2, 0, 1).float().div(255).unsqueeze(0)))
    ours = _localsr(dat_checkpoint, path, tile=64, halo=16)
    # FP32 on the CPU; the fused Conv+BN fast path may move a value by one level.
    assert _max_diff(ours, whole) <= 1


@pytest.mark.parametrize(("tile", "halo"), [(24, 8), (32, 16)])
def test_dat_tiles_match_a_plain_tile_loop(dat_checkpoint, picture, tile, halo):
    path, pixels = picture
    net = _reference_net(dat_checkpoint)
    plain = _plain_tiles(net, pixels, tile, halo, scale=2)
    ours = _localsr(dat_checkpoint, path, tile=tile, halo=halo)
    assert _max_diff(ours, plain) <= 1
