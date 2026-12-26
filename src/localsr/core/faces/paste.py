"""Paste a restored face back into the photo: its change only, feathered, tone matched."""

from __future__ import annotations

import functools
from dataclasses import dataclass

import numpy as np

from .align import SIZE, AlignedFace, _compose, _footprint


@dataclass(frozen=True)
class PasteOptions:
    """How a restored crop joins the photo. The defaults are for a 512 px crop.

    ``tone`` is how much of the restored crop's low-frequency change (colour and brightness,
    below roughly ``tone_sigma`` pixels of the crop) is taken back, so the face keeps the tone of
    the photo and only gains detail: 1 removes it, 0 keeps all of it.
    """

    # The face oval of the 512 px template where the model's change counts in full: centre and
    # half axes. Beyond it the change fades out over about ``feather`` pixels.
    oval_centre: tuple[float, float] = (256.0, 296.0)
    oval_axes: tuple[float, float] = (170.0, 215.0)
    feather: float = 22.0
    tone: float = 1.0
    tone_sigma: float = 20.0


@functools.lru_cache(maxsize=8)
def oval_mask(options: PasteOptions, *, size: int = SIZE) -> np.ndarray:
    """The feathered face oval in crop pixels, values 0..1, shape (size, size)."""
    import cv2

    scale = size / SIZE
    yy, xx = np.mgrid[0:size, 0:size].astype(np.float32)
    cx, cy = options.oval_centre[0] * scale, options.oval_centre[1] * scale
    ax, ay = options.oval_axes[0] * scale, options.oval_axes[1] * scale
    inside = ((xx + 0.5 - cx) / ax) ** 2 + ((yy + 0.5 - cy) / ay) ** 2 <= 1.0
    sigma = max(0.5, options.feather * scale / 2.0)
    mask = np.clip(cv2.GaussianBlur(inside.astype(np.float32), (0, 0), sigma), 0.0, 1.0)
    mask.setflags(write=False)
    return mask


# Mean difference between the colour channels of a crop (0..1) under which it counts as grey.
GREY_LIMIT = 0.006


def is_grey(crop: np.ndarray) -> bool:
    """Whether the crop has no colour (a black and white photograph)."""
    spread = np.abs(crop[..., 0] - crop[..., 1]).mean() + np.abs(crop[..., 1] - crop[..., 2]).mean()
    return bool(spread < GREY_LIMIT)


def crop_change(
    aligned: AlignedFace, restored: np.ndarray, options: PasteOptions, mask: np.ndarray
) -> np.ndarray:
    """The masked, tone-matched change of the model in crop pixels, (512, 512, 4): the three
    colour channels of the change and the mask in the last one."""
    import cv2

    change = restored.astype(np.float32) - aligned.crop
    if is_grey(aligned.crop):
        # A grey photograph stays grey: a colour cast the model adds is not pasted.
        change = np.repeat(change.mean(axis=2, keepdims=True), 3, axis=2)
    if options.tone > 0.0:
        low = cv2.GaussianBlur(change, (0, 0), options.tone_sigma)
        change = change - options.tone * low
    return np.concatenate([change * mask[..., None], mask[..., None]], axis=2)


def paste_change(
    out: np.ndarray,
    aligned: AlignedFace,
    restored: np.ndarray,
    *,
    strength: float = 1.0,
    options: PasteOptions | None = None,
    taken: list[tuple[tuple[int, int, int, int], np.ndarray]] | None = None,
) -> None:
    """Add the model's change of one face to ``out`` (float32 RGB, in place).

    ``taken`` lists the rectangles and masks of faces already pasted; where this face overlaps
    one, it gives way, so two close faces never add their changes twice.
    """
    options = options or PasteOptions()
    layers = crop_change(aligned, restored, options, oval_mask(options))
    paste_layers(out, aligned, layers, strength=strength, taken=taken)


def paste_layers(
    out: np.ndarray,
    aligned: AlignedFace,
    layers: np.ndarray,
    *,
    strength: float = 1.0,
    taken: list[tuple[tuple[int, int, int, int], np.ndarray]] | None = None,
) -> None:
    """Add the crop-space ``layers`` of ``crop_change`` (change times mask, and the mask) to
    ``out`` through the face's alignment."""
    import cv2

    height, width = out.shape[:2]
    x0, y0, x1, y1 = _footprint(aligned.matrix, SIZE, width, height)
    if x1 <= x0 or y1 <= y0 or strength <= 0.0:
        return
    scale = aligned.photo_per_crop
    matrix = aligned.matrix
    # A face smaller than the crop is averaged down first; sampling the change at every few
    # pixels would turn its fine detail into noise.
    if scale < 0.75:
        factor = max(scale * 1.25, 8.0 / SIZE)
        size = max(8, round(SIZE * factor))
        layers = cv2.resize(layers, (size, size), interpolation=cv2.INTER_AREA)
        matrix = _compose(matrix, np.array([[size / SIZE, 0, 0], [0, size / SIZE, 0]]))
    # From a pixel of the pasted rectangle to the photo, then through the alignment.
    shift = np.array([[1.0, 0.0, x0], [0.0, 1.0, y0]])
    # The inverse flag reads the matrix as photo -> crop, which is what it is.
    warped = cv2.warpAffine(
        layers,
        _compose(shift, matrix),
        (x1 - x0, y1 - y0),
        flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
        borderMode=cv2.BORDER_CONSTANT,
        borderValue=0,
    )
    change, weight = warped[..., :3], warped[..., 3:4]
    if taken is not None:
        for (tx0, ty0, tx1, ty1), tmask in taken:
            ox0, oy0, ox1, oy1 = max(x0, tx0), max(y0, ty0), min(x1, tx1), min(y1, ty1)
            if ox1 <= ox0 or oy1 <= oy0:
                continue
            busy = tmask[oy0 - ty0 : oy1 - ty0, ox0 - tx0 : ox1 - tx0]
            gap = np.clip(1.0 - busy, 0.0, 1.0)[..., None]
            change[oy0 - y0 : oy1 - y0, ox0 - x0 : ox1 - x0] *= gap
        taken.append(((x0, y0, x1, y1), np.clip(weight[..., 0], 0.0, 1.0)))
    out[y0:y1, x0:x1] += strength * change
