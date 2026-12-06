import numpy as np
import pytest
import torch

from localsr.core.partial_image import (
    fill_unfinished,
    partial_output_path,
    saved_tiles,
)


def test_fill_keeps_finished_tiles_and_matches_a_whole_resize_elsewhere():
    torch.manual_seed(0)
    source = torch.rand(3, 150, 70)
    scale = 4
    output = np.full((3, 600, 280), 7, dtype=np.uint8)
    finished = [(0, 0, 128, 128), (128, 256, 64, 64)]
    fill_unfinished(output, finished, source)
    for x, y, w, h in finished:
        assert (output[:, y : y + h, x : x + w] == 7).all()
    whole = (
        torch.nn.functional.interpolate(
            source.unsqueeze(0), scale_factor=(scale, scale), mode="bilinear", align_corners=False
        )[0]
        .clamp(0, 1)
        .mul(255)
        .round()
        .byte()
        .numpy()
    )
    mask = np.zeros((600, 280), dtype=bool)
    for x, y, w, h in finished:
        mask[y : y + h, x : x + w] = True
    # Banded and whole resizes agree everywhere outside the finished tiles: no seams.
    assert np.array_equal(output[:, ~mask], whole[:, ~mask])


def test_fill_refuses_an_output_that_is_not_a_whole_multiple():
    with pytest.raises(ValueError):
        fill_unfinished(np.zeros((3, 10, 10), dtype=np.uint8), [], torch.rand(3, 4, 4))


def test_saved_tiles_follow_a_smaller_output_scale():
    assert saved_tiles([(0, 0, 256, 256), (256, 0, 128, 256)], 4, 2) == [
        [0, 0, 128, 128],
        [128, 0, 64, 128],
    ]


def test_partial_names_never_replace_a_file(tmp_path):
    requested = tmp_path / "photo_upscaled_4x.png"
    first = partial_output_path(str(requested))
    assert first.endswith("photo_upscaled_4x_partial.png")
    (tmp_path / "photo_upscaled_4x_partial.png").write_bytes(b"x")
    assert partial_output_path(str(requested)).endswith("photo_upscaled_4x_partial-2.png")


class _StoppingFix:
    """A fix that inverts the top half of the picture (its finished tiles) and is stopped."""

    class _Writer:
        def __init__(self, array):
            self.array, self.shape = array, array.shape

        def get_array(self):
            return self.array

        def cleanup(self):
            pass

    def process_image(self, **kwargs):
        from localsr.core.partial_image import TilesStopped

        pixels = kwargs["img_data"]["tensor"].clamp(0, 1).mul(255).round().byte().numpy()
        out = np.zeros_like(pixels)
        half = pixels.shape[1] // 2
        out[:, :half] = 255 - pixels[:, :half]
        assert kwargs["keep_partial"]()
        raise TilesStopped(self._Writer(out), [(0, 0, pixels.shape[2], half)], 2)

    def release_model(self, path=None):
        pass

    def release_models_except(self, keep):
        pass


class _Adapter:
    allow_unverified_checkpoints = False

    def inspect(self, path):
        from localsr.core.model_adapter import NormalizedModelInfo

        return NormalizedModelInfo("Test", 1, 3, 3, True, False, 1, 1, path, [])

    def release(self):
        pass


@pytest.mark.parametrize("strength", [0.4, 0.75])
def test_a_stop_that_keeps_the_part_saves_a_same_size_fix_at_its_strength(tmp_path, strength):
    """The strength mix ran only after a whole fix, so the kept part of a fix at Light was
    saved at full strength (75.7 levels away from the Light mix on average)."""
    import threading
    from types import SimpleNamespace

    from PIL import Image

    from localsr.protocol.messages import JobCompleted
    from localsr.worker.image_job import ImageJobRunner

    rgb = np.random.default_rng(5).integers(0, 256, (40, 60, 3), dtype=np.uint8)
    Image.fromarray(rgb).save(tmp_path / "input.png")
    model = str(tmp_path / "noise.pth")
    data = {
        "job_id": "strength-stop",
        "image_path": str(tmp_path / "input.png"),
        "model_path": model,
        "output_path": str(tmp_path / "output.png"),
        "scratch_directory": str(tmp_path / "scratch"),
        "output_format": "png",
        "device": "cpu",
        "precision": "fp32",
        "tile_size": 64,
        "halo": 8,
        "jpeg_quality": 98,
        "preserve_metadata": True,
        "safe_memory": True,
        "output_scale": 1,
        "preview_enabled": False,
        "stages": [
            {
                "kind": "restore",
                "role": "primary",
                "fix": "noise",
                "model_id": "test_noise",
                "model_path": model,
                "params": {"strength": strength},
            }
        ],
    }
    emitted = []
    runner = ImageJobRunner(
        engine=_StoppingFix(),
        model_adapter=_Adapter(),
        cancel_event=threading.Event(),
        emit=emitted.append,
        emit_preview=lambda _packet: None,
        preview_factory=lambda *a, **k: SimpleNamespace(
            close=lambda: None, submit=lambda **_: False, flush=lambda: None
        ),
        keep_partial=lambda: True,
    )
    runner.run("strength-stop", data)
    completed = [m for m in emitted if isinstance(m, JobCompleted)][0]
    assert completed.partial
    saved = np.asarray(Image.open(completed.output_path).convert("RGB")).astype(np.int32)
    half = rgb.shape[0] // 2
    mixed = np.rint(rgb + strength * ((255 - rgb.astype(np.float64)) - rgb)).astype(np.int32)
    assert np.abs(saved[:half] - mixed[:half]).max() <= 1
    # The rest is the plain input, as it is for any kept part.
    assert np.abs(saved[half:] - rgb[half:]).max() <= 1


def test_finished_tiles_follow_a_target_size_that_is_not_a_whole_scale():
    from localsr.core.partial_image import saved_tiles

    # The model's x4 picture saved at x3.2 (a target size): every box shrinks by 0.8.
    assert saved_tiles([(0, 0, 100, 50)], 4, 3.2) == [[0, 0, 80, 40]]
    assert saved_tiles([(100, 200, 400, 400)], 4, 3) == [[75, 150, 300, 300]]


@pytest.mark.parametrize(
    "stem",
    [
        "a" * 251,
        "ü" * 125 + "x",  # 251 UTF-8 bytes across multi-byte characters
    ],
)
def test_partial_output_path_fits_long_and_multibyte_filenames(tmp_path, stem):
    from pathlib import Path

    from localsr.core.output_publish import owned_temporary, publish_output

    requested = tmp_path / f"{stem}.png"
    first = Path(partial_output_path(str(requested)))
    assert first.suffix == ".png"
    assert first.stem.endswith("_partial")
    assert len(first.name.encode("utf-8")) <= 255
    tmp = owned_temporary(tmp_path, "image")
    tmp.write_bytes(b"first")
    publish_output(tmp, first)
    assert first.is_file()

    second = Path(partial_output_path(str(requested)))
    assert second.suffix == ".png"
    assert second.stem.endswith("_partial-2")
    assert len(second.name.encode("utf-8")) <= 255
    tmp2 = owned_temporary(tmp_path, "image")
    tmp2.write_bytes(b"second")
    publish_output(tmp2, second)
    assert second.is_file()


@pytest.mark.parametrize(
    "stem",
    [
        "v" * 251,
        "é" * 125 + "z",  # 251 UTF-8 bytes
    ],
)
def test_partial_video_destination_fits_long_and_multibyte_filenames(tmp_path, stem):
    from localsr.core.output_publish import owned_temporary, publish_output
    from localsr.core.video_io import partial_destination

    requested = tmp_path / f"{stem}.mp4"
    first = partial_destination(requested, 12.0)
    assert first.suffix == ".mp4"
    assert first.stem.endswith("_partial_0m12s")
    assert len(first.name.encode("utf-8")) <= 255
    tmp = owned_temporary(tmp_path, "video")
    tmp.write_bytes(b"first")
    publish_output(tmp, first)
    assert first.is_file()

    second = partial_destination(requested, 12.0)
    assert second.suffix == ".mp4"
    assert second.stem.endswith("_partial_0m12s-2")
    assert len(second.name.encode("utf-8")) <= 255
    tmp2 = owned_temporary(tmp_path, "video")
    tmp2.write_bytes(b"second")
    publish_output(tmp2, second)
    assert second.is_file()
