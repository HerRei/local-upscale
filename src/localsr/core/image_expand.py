"""Generative Expand (Labs prototype, issue #270): make a photo larger and let FLUX.2 klein 4B
with fal's outpaint LoRA fill the new area.

The model only ever sees a small green canvas (the photo scaled into it, the new area pure
#00FF00) and answers with the whole canvas redrawn. It also redraws the photo's own area, off in
colour (green-tinted in the middle from the green border's bleed, a little off at the edge), so
the result is never used as it comes back:

1. a black-and-white photo gets a neutral new area (the model colours it),
2. the model's picture is enlarged to the real canvas size,
3. the difference between the photo and the model's redraw next to the photo's edge is carried
   into the new area: its slow part (the model's colour offset there) over the whole new area,
   its fine part over a short band, so the seam has no step and a second pass no band,
4. the photo's own pixels are pasted back untouched.

No colour statistic of the whole redraw is used: the green bleed sits in its middle, not in the
new area, and a match on it turned the new area magenta (real-model run, 22 Dec 2026).

Everything here is plain numpy/PIL so it can be tested without a model. ``run_passes`` is the
only part that calls the native runtime (through a callback the edit job gives it).
"""

from __future__ import annotations

import io
import math
import os
import struct
import sys
import zlib
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np
from PIL import Image, PngImagePlugin

# Limits of the prototype (Hermes + council, 22 Dec 2026). Each is one constant on purpose.
SIDE_SHARE_LIMIT = 0.5  # at most half of the photo's width / height on each side
MAX_PASSES = 2
MAX_TOTAL_PIXELS = 50_000_000  # the expanded picture, in pixels
MIN_SIDE = 64  # a photo smaller than this is too small to expand

FILL_RGB = (0, 255, 0)
DEFAULT_PROMPT = "Fill the green spaces according to the image"

FEATHER_MIN = 8
FEATHER_SHARE = 0.01  # of the canvas's short side: the fine part of the seam correction
FINE_SIGMA_SHARE = 0.01  # of the model picture's short side
COARSE_SIGMA_SHARE = 0.05  # the slow part: the model's colour offset along the photo's edge
COARSE_LIMIT = 40.0  # levels; the slow part never moves the new area further than this
RING_DEPTH = 3  # model pixels along the photo's edge where the seam correction is measured
EDGE_BAND_MIN = 8
EDGE_BAND_SHARE = 0.012  # 1D border match carried into the new area
EDGE_SIGMA = 1.5  # tangential blur along the border, in canvas pixels
EDGE_LIMIT = 35.0  # levels; ceiling on the 1D border match
PASS_OVERLAP_SHARE = 0.55  # outer share of an earlier pass's strip blended into the next pass
DETAIL_STRIP = 16  # inner border width where the photo's fine luma detail is measured
DETAIL_HIGH_PASS_SIGMA = 1.2
DETAIL_CORR_SIGMA = 0.65
DETAIL_FLOOR = 0.6  # cleaner than this: treat as smooth and add nothing
DETAIL_GAP = 0.4  # minimum deficit before adding fine luma detail
DETAIL_CAP = 3.0  # levels; noisy photos are never matched past this
DETAIL_GAIN = 0.65
REMAP_TILE = 8192  # well below OpenCV's SHRT_MAX remap limit
MONOCHROME_CHROMA = 12  # 99th percentile of max-min over RGB, 8-bit levels
SR_TILE = 256  # model-picture pixels per tile of the photo model
SR_HALO = 16  # context round each tile
SR_MIN_FACTOR = 1.5  # below this enlargement the photo model is not worth its load
LUMA = np.array([0.299, 0.587, 0.114], np.float32)
CHUNK_ROWS = 256

COMPOSITE_SOURCE_TYPE = (
    "http://cv.iptc.org/newscodes/digitalsourcetype/compositeWithTrainedAlgorithmicMedia"
)
XMP_KEY = "XML:com.adobe.xmp"
_XMP_PACKET = (
    '<?xpacket begin="\ufeff" id="W5M0MpCehiHzreSzNTczkc9d"?>'
    '<x:xmpmeta xmlns:x="adobe:ns:meta/" x:xmptk="LocalSR">'
    '<rdf:RDF xmlns:rdf="http://www.w3.org/1999/02/22-rdf-syntax-ns#">'
    '<rdf:Description rdf:about="" '
    'xmlns:Iptc4xmpExt="http://iptc.org/std/Iptc4xmpExt/2008-02-29/" '
    f'Iptc4xmpExt:DigitalSourceType="{COMPOSITE_SOURCE_TYPE}"/>'
    "</rdf:RDF></x:xmpmeta>"
    '<?xpacket end="w"?>'
)
_XMP_BYTES = _XMP_PACKET.encode("utf-8")
_MARK = COMPOSITE_SOURCE_TYPE.encode("ascii")

SIDES = ("left", "top", "right", "bottom")


@dataclass(frozen=True)
class Expand:
    """Pixels added on each side of the photo, in the photo's own pixels."""

    left: int
    top: int
    right: int
    bottom: int

    @property
    def total(self) -> int:
        return self.left + self.top + self.right + self.bottom

    def canvas(self, width: int, height: int) -> tuple[int, int]:
        return width + self.left + self.right, height + self.top + self.bottom


def _million(value: int) -> str:
    return f"{value // 1_000_000} million"


def side_limit(extent: int) -> int:
    """The most Expand adds on one side of a photo ``extent`` px long: half of it. The one place
    the cap is worked out; two passes of at most a quarter (rounded up) always reach it."""
    return math.floor(extent * SIDE_SHARE_LIMIT)


def parse_expand(raw: object, width: int, height: int) -> Expand:
    """The request's ``expand`` as an Expand, or a ValueError a person can read."""
    if not isinstance(raw, dict) or set(raw) != set(SIDES):
        raise ValueError("expand needs left, top, right and bottom, in pixels.")
    values = {}
    for side in SIDES:
        value = raw[side]
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"expand {side} must be a whole number of pixels, 0 or more.")
        values[side] = value
    add = Expand(**values)
    if add.total <= 0:
        raise ValueError("expand adds nothing: make at least one side larger.")
    if min(width, height) < MIN_SIDE:
        raise ValueError(f"This photo is too small to expand (under {MIN_SIDE} px on a side).")
    for side in SIDES:
        dimension = width if side in ("left", "right") else height
        if values[side] > side_limit(dimension):
            raise ValueError(
                f"Expand adds at most half of the photo on each side: {side} is "
                f"{values[side]} px, the limit is {side_limit(dimension)} px."
            )
    canvas_w, canvas_h = add.canvas(width, height)
    if canvas_w * canvas_h > MAX_TOTAL_PIXELS:
        raise ValueError(
            f"The expanded picture would be {canvas_w} × {canvas_h} px; Expand stops at "
            f"{_million(MAX_TOTAL_PIXELS)} pixels in total."
        )
    return add


def plan_passes(add: Expand, width: int, height: int) -> list[Expand]:
    """Split the expansion into passes of at most a quarter of the photo per side (the add-on
    is trained on 5-25 % per side). More than MAX_PASSES is never needed: the sides are limited
    to half the photo."""
    # Half the side limit, rounded up: two passes then always reach the cap, also on odd sizes.
    limits = {
        "left": (side_limit(width) + 1) // 2,
        "right": (side_limit(width) + 1) // 2,
        "top": (side_limit(height) + 1) // 2,
        "bottom": (side_limit(height) + 1) // 2,
    }
    first = {side: min(getattr(add, side), limits[side]) for side in SIDES}
    rest = {side: getattr(add, side) - first[side] for side in SIDES}
    passes = [Expand(**first)] if any(first.values()) else []
    if any(rest.values()):
        passes.append(Expand(**rest))
    if not passes or len(passes) > MAX_PASSES:  # pragma: no cover - the side limit forbids it
        raise ValueError("Expand needs more passes than the prototype allows.")
    return passes


def build_reference(
    photo: Image.Image, add: Expand, dimensions: tuple[int, int]
) -> tuple[Image.Image, tuple[int, int, int, int]]:
    """The canvas the model is given: the photo scaled into ``dimensions``, pure green round it.

    Returns the canvas and the box the photo occupies in it."""
    width, height = photo.size
    canvas_w, canvas_h = add.canvas(width, height)
    model_w, model_h = dimensions
    scale_x, scale_y = model_w / canvas_w, model_h / canvas_h
    x0, x1 = round(add.left * scale_x), round((add.left + width) * scale_x)
    y0, y1 = round(add.top * scale_y), round((add.top + height) * scale_y)
    x1, y1 = max(x1, x0 + 1), max(y1, y0 + 1)
    reference = Image.new("RGB", dimensions, FILL_RGB)
    small = photo.convert("RGB").resize((x1 - x0, y1 - y0), Image.Resampling.LANCZOS)
    reference.paste(small, (x0, y0))
    small.close()
    return reference, (x0, y0, x1, y1)


def _smoothstep(value: np.ndarray) -> np.ndarray:
    value = np.clip(value, 0.0, 1.0)
    return value * value * (3.0 - 2.0 * value)


def is_monochrome(pixels: np.ndarray) -> bool:
    """True for a black-and-white photo (also one saved as RGB): next to no colour anywhere."""
    rgb = np.asarray(pixels)[..., :3].astype(np.int16)
    chroma = rgb.max(-1) - rgb.min(-1)
    return float(np.percentile(chroma, 99)) <= MONOCHROME_CHROMA


def _neutral(picture: np.ndarray, like: np.ndarray) -> np.ndarray:
    """``picture``'s light and dark in the faint tint of ``like`` (zero for a true grey photo)."""
    tint = (like - (like @ LUMA)[..., None]).mean((0, 1))
    return np.clip((picture @ LUMA)[..., None] + tint, 0.0, 255.0).astype(np.float32)


def _aligned_model_axis(
    canvas_size: int, o0: int, o1: int, model_size: int, m0: int, m1: int
) -> np.ndarray:
    """Continuous model coordinate (0..model_size) at each canvas pixel centre so that
    (0, o0, o1, canvas_size) lands on (0, m0, m1, model_size) without rounding drift."""
    if o0 == 0:
        xp = [0.0]
        mp = [float(m0)]
    else:
        xp = [0.0, float(o0)]
        mp = [0.0, float(m0)]
    if o1 == canvas_size:
        xp.append(float(canvas_size))
        mp.append(float(m1))
    else:
        xp.extend([float(o1), float(canvas_size)])
        mp.extend([float(m1), float(model_size)])
    return np.interp(np.arange(canvas_size, dtype=np.float64) + 0.5, xp, mp)


def _warp_enlarged(out: np.ndarray, ex_idx: np.ndarray, ey_idx: np.ndarray) -> None:
    import cv2

    height, width = out.shape[:2]
    if float(np.max(np.abs(ex_idx - np.arange(width, dtype=np.float32)))) > 1e-3:
        for top in range(0, height, CHUNK_ROWS):
            bottom = min(height, top + CHUNK_ROWS)
            ch = bottom - top
            row_src = out[top:bottom].copy() if width > REMAP_TILE else out[top:bottom]
            map_y = np.arange(ch, dtype=np.float32)[:, None]
            for start in range(0, width, REMAP_TILE):
                end = min(width, start + REMAP_TILE)
                sub = ex_idx[start:end]
                sx0 = max(0, int(math.floor(float(sub.min()))) - 3)
                sx1 = min(width, int(math.ceil(float(sub.max()))) + 4)
                mx = np.broadcast_to((sub - sx0)[None, :], (ch, end - start))
                my = np.broadcast_to(map_y, (ch, end - start))
                out[top:bottom, start:end] = cv2.remap(
                    row_src[:, sx0:sx1], mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
                )
    if float(np.max(np.abs(ey_idx - np.arange(height, dtype=np.float32)))) > 1e-3:
        for left in range(0, width, CHUNK_ROWS):
            right = min(width, left + CHUNK_ROWS)
            cw = right - left
            col_src = out[:, left:right].copy() if height > REMAP_TILE else out[:, left:right]
            map_x = np.arange(cw, dtype=np.float32)[None, :]
            for start in range(0, height, REMAP_TILE):
                end = min(height, start + REMAP_TILE)
                sub = ey_idx[start:end]
                sy0 = max(0, int(math.floor(float(sub.min()))) - 3)
                sy1 = min(height, int(math.ceil(float(sub.max()))) + 4)
                mx = np.broadcast_to(map_x, (end - start, cw))
                my = np.broadcast_to((sub - sy0)[:, None], (end - start, cw))
                out[start:end, left:right] = cv2.remap(
                    col_src[sy0:sy1], mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE
                )


def _blur_border_1d(values: np.ndarray, sigma: float = EDGE_SIGMA) -> np.ndarray:
    radius = max(1, math.ceil(3.5 * sigma))
    offsets = np.arange(-radius, radius + 1, dtype=np.float32)
    kernel = np.exp(-0.5 * (offsets / sigma) ** 2)
    kernel /= kernel.sum()
    padded = np.pad(values, ((radius, radius), (0, 0)), mode="edge")
    smooth = np.zeros_like(values, dtype=np.float32)
    for index, tap in enumerate(kernel):
        smooth += float(tap) * padded[index : index + len(values)]
    if len(values) <= 4:
        return smooth
    detail = values - smooth
    lap = values[2:] - 2.0 * values[1:-1] + values[:-2]
    noise = 1.4826 * float(np.median(np.abs(lap))) / math.sqrt(6.0)
    thresh = max(0.5, 2.5 * noise)
    mag = np.max(np.abs(detail), axis=1, keepdims=True)
    return smooth + detail * _smoothstep((mag - 0.5 * thresh) / (1.5 * thresh))


def _apply_border_continuity(
    out: np.ndarray,
    original: np.ndarray,
    add: Expand,
    ox0: int,
    oy0: int,
    ox1: int,
    oy1: int,
    protected: tuple[int, int, int, int],
    tint: np.ndarray | None,
) -> None:
    canvas_h, canvas_w = out.shape[:2]
    height, width = oy1 - oy0, ox1 - ox0
    px0, py0, px1, py1 = protected
    orig_rgb = original[..., :3].astype(np.float32)
    base_band = round(EDGE_BAND_SHARE * min(canvas_w, canvas_h))

    def border_delta(raw: np.ndarray) -> np.ndarray:
        if tint is not None:
            raw = np.repeat((raw @ LUMA)[:, None], 3, axis=1)
        return np.clip(_blur_border_1d(raw), -EDGE_LIMIT, EDGE_LIMIT)

    diff_l = diff_r = diff_t = diff_b = None
    diff_l_pad = diff_r_pad = diff_t_pad = diff_b_pad = None
    band_l = band_r = band_t = band_b = 0.0

    if add.left > 0:
        band_l = float(max(EDGE_BAND_MIN, min(add.left, base_band)))
        diff_l = border_delta(orig_rgb[:, 0] - out[oy0:oy1, ox0 - 1].astype(np.float32))
        diff_l_pad = np.pad(diff_l, ((oy0, canvas_h - oy1), (0, 0)), mode="edge")
    if add.right > 0:
        band_r = float(max(EDGE_BAND_MIN, min(add.right, base_band)))
        diff_r = border_delta(orig_rgb[:, -1] - out[oy0:oy1, ox1].astype(np.float32))
        diff_r_pad = np.pad(diff_r, ((oy0, canvas_h - oy1), (0, 0)), mode="edge")
    if add.top > 0:
        band_t = float(max(EDGE_BAND_MIN, min(add.top, base_band)))
        diff_t = border_delta(orig_rgb[0, :] - out[oy0 - 1, ox0:ox1].astype(np.float32))
        diff_t_pad = np.pad(diff_t, ((ox0, canvas_w - ox1), (0, 0)), mode="edge")
    if add.bottom > 0:
        band_b = float(max(EDGE_BAND_MIN, min(add.bottom, base_band)))
        diff_b = border_delta(orig_rgb[-1, :] - out[oy1, ox0:ox1].astype(np.float32))
        diff_b_pad = np.pad(diff_b, ((ox0, canvas_w - ox1), (0, 0)), mode="edge")

    max_band = max(band_l, band_r, band_t, band_b)
    if max_band <= 0.0:
        return

    xs = np.arange(canvas_w)
    dx = np.maximum(np.maximum(ox0 - xs, xs - (ox1 - 1)), 0).astype(np.float32)
    for top in range(0, canvas_h, CHUNK_ROWS):
        bottom = min(canvas_h, top + CHUNK_ROWS)
        ys = np.arange(top, bottom)
        dy = np.maximum(np.maximum(oy0 - ys, ys - (oy1 - 1)), 0).astype(np.float32)
        dist = np.hypot(dx[None, :], dy[:, None])
        active = (dist > 0.0) & (dist < max_band + 1.0)
        if not active.any():
            continue
        ch = bottom - top
        reach = np.maximum(dist - 1.0, 0.0)
        term_x = np.zeros((ch, canvas_w, 3), dtype=np.float32)
        if diff_l_pad is not None:
            wl = _smoothstep(1.0 - reach[:, :ox0] / band_l)[..., None]
            term_x[:, :ox0] = diff_l_pad[top:bottom, None, :] * wl
        if diff_r_pad is not None:
            wr = _smoothstep(1.0 - reach[:, ox1:] / band_r)[..., None]
            term_x[:, ox1:] = diff_r_pad[top:bottom, None, :] * wr
        term_y = np.zeros((ch, canvas_w, 3), dtype=np.float32)
        if diff_t_pad is not None and top < oy0:
            cut = min(ch, oy0 - top)
            wt = _smoothstep(1.0 - reach[:cut, :] / band_t)[..., None]
            term_y[:cut] = diff_t_pad[None, :, :] * wt
        if diff_b_pad is not None and bottom > oy1:
            start = max(0, oy1 - top)
            wb = _smoothstep(1.0 - reach[start:, :] / band_b)[..., None]
            term_y[start:] = diff_b_pad[None, :, :] * wb
        share_x = _smoothstep(dx[None, :] / np.maximum(dx[None, :] + dy[:, None], 1e-6))[..., None]
        delta = share_x * term_x + (1.0 - share_x) * term_y
        view = out[top:bottom].astype(np.float32) + np.where(active[..., None], delta, 0.0)
        if tint is not None:
            outer = dist > 0.0
            projected = (view @ LUMA)[..., None] + tint
            view = np.where(outer[..., None], projected, view)
        out[top:bottom] = np.rint(np.clip(view, 0.0, 255.0)).astype(np.uint8)

    # Carry the same 1D match just inside an earlier pass's strip before blending the passes, so
    # both sides of the pass join sit at the same level and edges line up through the feather.
    overlap_l = diff_l is not None and px0 > 0
    overlap_r = diff_r is not None and px1 < width
    overlap_t = diff_t is not None and py0 > 0
    overlap_b = diff_b is not None and py1 < height
    if not (overlap_l or overlap_r or overlap_t or overlap_b):
        return
    lx = np.arange(width, dtype=np.float32)
    wx_l = _smoothstep(1.0 - lx / band_l) if overlap_l else np.zeros(width, np.float32)
    wx_r = (
        _smoothstep(1.0 - (width - 1.0 - lx) / band_r) if overlap_r else np.zeros(width, np.float32)
    )
    wx_mag = np.maximum(wx_l, wx_r)
    for r0 in range(0, height, CHUNK_ROWS):
        r1 = min(height, r0 + CHUNK_ROWS)
        ly = np.arange(r0, r1, dtype=np.float32)
        wy_t = _smoothstep(1.0 - ly / band_t) if overlap_t else np.zeros(r1 - r0, np.float32)
        wy_b = (
            _smoothstep(1.0 - (height - 1.0 - ly) / band_b)
            if overlap_b
            else np.zeros(r1 - r0, np.float32)
        )
        wy_mag = np.maximum(wy_t, wy_b)
        if not (wx_mag.any() or wy_mag.any()):
            continue
        in_x = np.zeros((r1 - r0, width, 3), dtype=np.float32)
        if overlap_l and diff_l is not None:
            in_x += diff_l[r0:r1, None, :] * wx_l[None, :, None]
        if overlap_r and diff_r is not None:
            in_x += diff_r[r0:r1, None, :] * wx_r[None, :, None]
        in_y = np.zeros((r1 - r0, width, 3), dtype=np.float32)
        if overlap_t and diff_t is not None:
            in_y += diff_t[None, :, :] * wy_t[:, None, None]
        if overlap_b and diff_b is not None:
            in_y += diff_b[None, :, :] * wy_b[:, None, None]
        scale = np.maximum(wx_mag[None, :], wy_mag[:, None]) / np.maximum(
            wx_mag[None, :] + wy_mag[:, None], 1e-6
        )
        inside_view = out[oy0 + r0 : oy0 + r1, ox0:ox1].astype(np.float32)
        inside_view += (in_x + in_y) * scale[..., None]
        if tint is not None:
            inside_view = (inside_view @ LUMA)[..., None] + tint
        out[oy0 + r0 : oy0 + r1, ox0:ox1] = np.rint(np.clip(inside_view, 0.0, 255.0)).astype(
            np.uint8
        )


def _high_pass_mad_sigma(samples: list[np.ndarray]) -> float:
    if not samples:
        return 0.0
    values = np.concatenate([part.ravel() for part in samples])
    if values.size == 0:
        return 0.0
    return 1.4826 * float(np.median(np.abs(values)))


def _match_fine_luma_detail(
    out: np.ndarray,
    orig_true: np.ndarray,
    add: Expand,
    ox0: int,
    oy0: int,
    ox1: int,
    oy1: int,
    true_box: tuple[int, int, int, int],
) -> None:
    import cv2

    canvas_h, canvas_w = out.shape[:2]
    tx0, ty0, tx1, ty1 = true_box
    th, tw = orig_true.shape[:2]
    sw = min(DETAIL_STRIP, tw // 2, th // 2)
    if sw < 4:
        return

    halo = 4
    orig_hp: list[np.ndarray] = []
    if tx0 > 0:
        sub = orig_true[:, : min(tw, sw + halo)].astype(np.float32) @ LUMA
        orig_hp.append(
            (
                sub
                - cv2.GaussianBlur(
                    sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT
                )
            )[:, :sw]
        )
    if tx1 < canvas_w:
        sub = orig_true[:, max(0, tw - sw - halo) :].astype(np.float32) @ LUMA
        orig_hp.append(
            (
                sub
                - cv2.GaussianBlur(
                    sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT
                )
            )[:, -sw:]
        )
    if ty0 > 0:
        sub = orig_true[: min(th, sw + halo), :].astype(np.float32) @ LUMA
        orig_hp.append(
            (
                sub
                - cv2.GaussianBlur(
                    sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT
                )
            )[:sw, :]
        )
    if ty1 < canvas_h:
        sub = orig_true[max(0, th - sw - halo) :, :].astype(np.float32) @ LUMA
        orig_hp.append(
            (
                sub
                - cv2.GaussianBlur(
                    sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT
                )
            )[-sw:, :]
        )
    sigma_orig = _high_pass_mad_sigma(orig_hp)
    if sigma_orig < DETAIL_FLOOR:
        return
    sigma_orig = min(sigma_orig, DETAIL_CAP)

    gen_hp: list[np.ndarray] = []
    reach = 32
    if add.left >= 4:
        sub = out[oy0:oy1, max(0, ox0 - reach) : ox0].astype(np.float32) @ LUMA
        gen_hp.append(
            sub
            - cv2.GaussianBlur(sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT)
        )
    if add.right >= 4:
        sub = out[oy0:oy1, ox1 : min(canvas_w, ox1 + reach)].astype(np.float32) @ LUMA
        gen_hp.append(
            sub
            - cv2.GaussianBlur(sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT)
        )
    if add.top >= 4:
        sub = out[max(0, oy0 - reach) : oy0, ox0:ox1].astype(np.float32) @ LUMA
        gen_hp.append(
            sub
            - cv2.GaussianBlur(sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT)
        )
    if add.bottom >= 4:
        sub = out[oy1 : min(canvas_h, oy1 + reach), ox0:ox1].astype(np.float32) @ LUMA
        gen_hp.append(
            sub
            - cv2.GaussianBlur(sub, (0, 0), DETAIL_HIGH_PASS_SIGMA, borderType=cv2.BORDER_REFLECT)
        )
    sigma_gen = _high_pass_mad_sigma(gen_hp)
    if sigma_orig <= sigma_gen + DETAIL_GAP:
        return

    amp = DETAIL_GAIN * math.sqrt(max(0.0, sigma_orig * sigma_orig - sigma_gen * sigma_gen))
    crc = zlib.crc32(np.ascontiguousarray(orig_true[0]).tobytes())
    crc = zlib.crc32(np.ascontiguousarray(orig_true[-1]).tobytes(), crc)
    crc = zlib.crc32(np.ascontiguousarray(orig_true[:, 0]).tobytes(), crc)
    crc = zlib.crc32(np.ascontiguousarray(orig_true[:, -1]).tobytes(), crc)
    seed = (crc ^ ((canvas_w & 0xFFFF) << 16) ^ (canvas_h & 0xFFFF)) & 0xFFFFFFFF
    rng = np.random.default_rng(seed)

    impulse = np.zeros((9, 9), dtype=np.float32)
    impulse[4, 4] = 1.0
    unit_std = max(
        float(np.linalg.norm(cv2.GaussianBlur(impulse, (0, 0), DETAIL_CORR_SIGMA))), 1e-6
    )
    noise_halo = 3
    tail = rng.standard_normal((2 * noise_halo, canvas_w), dtype=np.float32)
    xs = np.arange(canvas_w)
    dtx = np.maximum(np.maximum(tx0 - xs, xs - (tx1 - 1)), 0).astype(np.float32)

    for top in range(0, canvas_h, CHUNK_ROWS):
        bottom = min(canvas_h, top + CHUNK_ROWS)
        ch = bottom - top
        fresh = rng.standard_normal((ch, canvas_w), dtype=np.float32)
        raw = np.concatenate([tail, fresh], axis=0)
        tail = raw[-2 * noise_halo :]
        ys = np.arange(top, bottom)
        dty = np.maximum(np.maximum(ty0 - ys, ys - (ty1 - 1)), 0).astype(np.float32)
        dist_true = np.hypot(dtx[None, :], dty[:, None])
        fade = _smoothstep((dist_true - 1.0) / 3.0)
        if not fade.any():
            continue
        corr = (
            cv2.GaussianBlur(raw, (0, 0), DETAIL_CORR_SIGMA, borderType=cv2.BORDER_REFLECT)[
                noise_halo:-noise_halo
            ]
            / unit_std
        )
        view = out[top:bottom].astype(np.float32)
        luma_norm = (view @ LUMA) / 255.0
        tone = np.clip(1.0 - (2.0 * luma_norm - 1.0) ** 4, 0.0, 1.0)
        delta = (amp * tone * fade * corr)[..., None]
        out[top:bottom] = np.rint(np.clip(view + delta, 0.0, 255.0)).astype(np.uint8)


def compose(
    photo: Image.Image,
    add: Expand,
    model: Image.Image,
    reference: Image.Image,
    box: tuple[int, int, int, int],
    *,
    upscale: Callable[[Image.Image, tuple[int, int]], Image.Image] | None = None,
    protected_box: tuple[int, int, int, int] | None = None,
) -> Image.Image:
    """The photo on its larger canvas, the new area from ``model``, the photo's pixels exact.

    ``reference`` and ``box`` are what ``build_reference`` gave; ``model`` is what the model
    returned for it. ``upscale`` brings the model's picture to the canvas size (default
    bicubic; the host may pass a super-resolution step). ``protected_box`` marks the true
    original photo inside ``photo`` during a second pass so the earlier pass's outer strip
    can blend smoothly into the new pass while the original photo stays untouched."""
    import cv2

    has_alpha = photo.mode in ("RGBA", "LA") or photo.has_transparency_data
    original = np.asarray(photo.convert("RGBA" if has_alpha else "RGB"))
    height, width = original.shape[:2]
    px0, py0, px1, py1 = (0, 0, width, height) if protected_box is None else protected_box
    px0, py0 = max(0, min(px0, width)), max(0, min(py0, height))
    px1, py1 = max(px0, min(px1, width)), max(py0, min(py1, height))
    has_pass_overlap = (
        (px0 > 0 and add.left > 0)
        or (py0 > 0 and add.top > 0)
        or (px1 < width and add.right > 0)
        or (py1 < height and add.bottom > 0)
    )

    canvas_w, canvas_h = add.canvas(width, height)
    if model.size != reference.size:
        model = model.convert("RGB").resize(reference.size, Image.Resampling.LANCZOS)
    model_f = np.asarray(model.convert("RGB"), dtype=np.float32)
    reference_f = np.asarray(reference.convert("RGB"), dtype=np.float32)
    model_h, model_w = model_f.shape[:2]
    x0, y0, x1, y1 = box
    truth = reference_f[y0:y1, x0:x1]

    # 1. A black-and-white photo: the model's colour is dropped, its light and dark kept.
    monochrome = is_monochrome(truth)
    tint = None
    if monochrome:
        model_f = _neutral(model_f, truth)
        tint = (truth - (truth @ LUMA)[..., None]).mean((0, 1))

    # 2. The seam: the photo minus the model's redraw of it, as two smooth fields carried out
    # from the photo's edge: the slow part (the model's colour offset there) over the whole new
    # area, the rest over a short band.
    # Only a thin ring along the photo's edge is measured (a blur over the whole redraw would
    # pull its green middle into the edge).
    residual = truth - model_f[y0:y1, x0:x1]
    ring = np.zeros(residual.shape[:2], np.float32)
    depth = min(RING_DEPTH, max(1, (y1 - y0) // 2), max(1, (x1 - x0) // 2))
    ring[:depth], ring[-depth:], ring[:, :depth], ring[:, -depth:] = 1.0, 1.0, 1.0, 1.0
    short = min(model_w, model_h)

    def ring_blur(sigma):
        def blur(values):
            return cv2.GaussianBlur(values, (0, 0), sigma, borderType=cv2.BORDER_REFLECT)

        return blur(residual * ring[..., None]) / np.maximum(blur(ring), 1e-6)[..., None]

    fine_sigma = max(2.0, FINE_SIGMA_SHARE * short)
    fine = ring_blur(fine_sigma)
    coarse = np.clip(ring_blur(max(4.0, COARSE_SIGMA_SHARE * short)), -COARSE_LIMIT, COARSE_LIMIT)
    interior_fine = fine
    if has_pass_overlap:
        full_fine = cv2.GaussianBlur(residual, (0, 0), fine_sigma, borderType=cv2.BORDER_REFLECT)
        bh, bw = residual.shape[:2]
        d_box = np.minimum(
            np.minimum(np.arange(bh), np.arange(bh)[::-1])[:, None],
            np.minimum(np.arange(bw), np.arange(bw)[::-1])[None, :],
        ).astype(np.float32)
        edge_w = _smoothstep(1.0 - d_box / max(float(depth + 1), 4.0))[..., None]
        interior_fine = edge_w * fine + (1.0 - edge_w) * full_fine
    pad = ((y0, model_h - y1), (x0, model_w - x1), (0, 0))
    coarse_field = np.pad(coarse, pad, mode="edge")
    detail_field = np.pad(interior_fine - coarse, pad, mode="edge")

    # 3. The model's picture at the canvas size, aligned to the exact photo border.
    ox0, oy0 = add.left, add.top
    ox1, oy1 = ox0 + width, oy0 + height
    model_x = _aligned_model_axis(canvas_w, ox0, ox1, model_w, x0, x1)
    model_y = _aligned_model_axis(canvas_h, oy0, oy1, model_h, y0, y1)
    ex_idx = (model_x * (canvas_w / model_w) - 0.5).astype(np.float32)
    ey_idx = (model_y * (canvas_h / model_h) - 0.5).astype(np.float32)

    model_image = Image.fromarray(np.rint(model_f).astype(np.uint8))
    enlarge = upscale or (lambda image, size: image.resize(size, Image.Resampling.BICUBIC))
    enlarged = enlarge(model_image, (canvas_w, canvas_h)).convert("RGB")
    model_image.close()
    out = np.array(enlarged, dtype=np.uint8)
    enlarged.close()
    _warp_enlarged(out, ex_idx, ey_idx)

    # 4. Add the correction to the new area, in strips of rows.
    feather = max(FEATHER_MIN, round(FEATHER_SHARE * min(canvas_w, canvas_h)))
    xs = np.arange(canvas_w)
    dx = np.maximum(np.maximum(ox0 - xs, xs - (ox1 - 1)), 0).astype(np.float32)
    fx_idx = np.clip(model_x - 0.5, 0.0, float(model_w - 1)).astype(np.float32)
    fy_idx = np.clip(model_y - 0.5, 0.0, float(model_h - 1)).astype(np.float32)
    fx0 = np.floor(fx_idx).astype(np.intp)
    fx1 = np.minimum(fx0 + 1, model_w - 1)
    fwx = (fx_idx - fx0)[None, :, None]

    def field_rows(field: np.ndarray, top: int, bottom: int) -> np.ndarray:
        sub_y = fy_idx[top:bottom]
        fy0 = np.floor(sub_y).astype(np.intp)
        fy1 = np.minimum(fy0 + 1, model_h - 1)
        fwy = (sub_y - fy0)[:, None, None]
        vert = field[fy0] * (1.0 - fwy) + field[fy1] * fwy
        return vert[:, fx0] * (1.0 - fwx) + vert[:, fx1] * fwx

    for top in range(0, canvas_h, CHUNK_ROWS):
        bottom = min(canvas_h, top + CHUNK_ROWS)
        ys = np.arange(top, bottom)
        dy = np.maximum(np.maximum(oy0 - ys, ys - (oy1 - 1)), 0).astype(np.float32)
        distance = np.hypot(dx[None, :], dy[:, None])
        weight = _smoothstep(1.0 - distance / float(feather))
        correction = field_rows(coarse_field, top, bottom)
        if weight.any():
            correction += field_rows(detail_field, top, bottom) * weight[..., None]
        view = out[top:bottom].astype(np.float32)
        if tint is not None:
            view = (view @ LUMA)[..., None] + tint
        out[top:bottom] = np.rint(np.clip(view + correction, 0.0, 255.0)).astype(np.uint8)

    _apply_border_continuity(out, original, add, ox0, oy0, ox1, oy1, (px0, py0, px1, py1), tint)
    true_box = (ox0 + px0, oy0 + py0, ox0 + px1, oy0 + py1)
    if px1 > px0 and py1 > py0:
        _match_fine_luma_detail(
            out, original[py0:py1, px0:px1, :3], add, ox0, oy0, ox1, oy1, true_box
        )

    # 5. The photo itself, untouched (with an earlier pass's outer strip feathered if present).
    if has_pass_overlap:
        wx = np.ones(width, dtype=np.float32)
        lx = np.arange(width, dtype=np.float32)
        if add.left > 0 and px0 > 0:
            wx = np.minimum(wx, _smoothstep((lx + 0.5) / max(1.0, PASS_OVERLAP_SHARE * px0)))
        if add.right > 0 and px1 < width:
            wx = np.minimum(
                wx, _smoothstep((width - lx - 0.5) / max(1.0, PASS_OVERLAP_SHARE * (width - px1)))
            )
        wy = np.ones(height, dtype=np.float32)
        ly = np.arange(height, dtype=np.float32)
        if add.top > 0 and py0 > 0:
            wy = np.minimum(wy, _smoothstep((ly + 0.5) / max(1.0, PASS_OVERLAP_SHARE * py0)))
        if add.bottom > 0 and py1 < height:
            wy = np.minimum(
                wy, _smoothstep((height - ly - 0.5) / max(1.0, PASS_OVERLAP_SHARE * (height - py1)))
            )
        for r0 in range(0, height, CHUNK_ROWS):
            r1 = min(height, r0 + CHUNK_ROWS)
            keep = (wy[r0:r1, None] * wx[None, :])[..., None]
            cur_rgb = original[r0:r1, :, :3].astype(np.float32)
            gen_rgb = out[oy0 + r0 : oy0 + r1, ox0:ox1].astype(np.float32)
            blended = cur_rgb * keep + gen_rgb * (1.0 - keep)
            if tint is not None:
                blended = (blended @ LUMA)[..., None] + tint
            out[oy0 + r0 : oy0 + r1, ox0:ox1] = np.rint(np.clip(blended, 0.0, 255.0)).astype(
                np.uint8
            )
        if has_alpha:
            result = np.empty((canvas_h, canvas_w, 4), dtype=np.uint8)
            result[..., :3] = out
            result[..., 3] = 255
            for r0 in range(0, height, CHUNK_ROWS):
                r1 = min(height, r0 + CHUNK_ROWS)
                keep_a = wy[r0:r1, None] * wx[None, :]
                alpha = original[r0:r1, :, 3].astype(np.float32) * keep_a + 255.0 * (1.0 - keep_a)
                result[oy0 + r0 : oy0 + r1, ox0:ox1, 3] = np.rint(
                    np.clip(alpha, 0.0, 255.0)
                ).astype(np.uint8)
            result[true_box[1] : true_box[3], true_box[0] : true_box[2]] = original[
                py0:py1, px0:px1
            ]
            return Image.fromarray(result, mode="RGBA")
        out[true_box[1] : true_box[3], true_box[0] : true_box[2]] = original[py0:py1, px0:px1]
        return Image.fromarray(out, mode="RGB")

    if has_alpha:
        result = np.empty((canvas_h, canvas_w, 4), dtype=np.uint8)
        result[..., :3] = out
        result[..., 3] = 255
        result[oy0:oy1, ox0:ox1] = original
        return Image.fromarray(result, mode="RGBA")
    out[oy0:oy1, ox0:ox1] = original
    return Image.fromarray(out, mode="RGB")


def _torch_device(device: str):
    import torch

    from .hardware import mps_usable

    kind = device.partition(":")[0]
    if kind == "cuda" and torch.cuda.is_available():
        return torch.device(device)
    if kind == "mps" and mps_usable():
        return torch.device("mps")
    return torch.device("cpu")


def photo_model_device(device: str, *, torch_module=None) -> str:
    """Where the photo model runs for a job on ``device``: there, except on a ROCm gfx906 GPU
    (Radeon VII) whose rocBLAS has no GEMM library in this engine (``rocm_env.
    gfx906_blas_missing``: the torch wheel ships none, and the engine's own gfx906 library is
    switched on only when every visible GPU is gfx906). rocBLAS then aborts the whole process
    at the first such call (ddp, 22 Dec 2026), which no fallback can catch; the CPU enlarges
    instead."""
    from localsr.core import rocm_env

    if rocm_env.gfx906_blas_missing(device, torch_module=torch_module):
        return "cpu"
    return device


def model_upscaler(path: str, device: str, *, log: Callable[[str], None] | None = None):
    """``compose``'s ``upscale`` through the app's photo model at ``path``: the model picture is
    enlarged by the network (in tiles), then brought to the canvas size with Lanczos. The file
    goes through the same checks as any upscale (catalog SHA-256, no unverified pickles).

    A failure while enlarging (memory, a driver) falls back to bicubic and says so in ``log``."""
    import torch

    from localsr.core.model_adapter import ModelAdapter

    chosen = photo_model_device(device)
    if chosen != device and log is not None:
        log(
            "The new area is enlarged on the CPU: this GPU (Radeon VII) cannot run the photo model."
        )
    torch_device = _torch_device(chosen)
    dtype = torch.float16 if torch_device.type == "cuda" else torch.float32
    adapter = ModelAdapter(allow_unverified_checkpoints=False)
    network, parsed = adapter.load(path, torch_device, dtype)
    scale = int(parsed.scale)

    def enlarge(picture: np.ndarray) -> np.ndarray:
        height, width = picture.shape[:2]
        out = np.empty((height * scale, width * scale, 3), np.uint8)
        with torch.inference_mode():
            for y0 in range(0, height, SR_TILE):
                for x0 in range(0, width, SR_TILE):
                    y1, x1 = min(height, y0 + SR_TILE), min(width, x0 + SR_TILE)
                    ya, xa = max(0, y0 - SR_HALO), max(0, x0 - SR_HALO)
                    yb, xb = min(height, y1 + SR_HALO), min(width, x1 + SR_HALO)
                    tile = torch.from_numpy(
                        np.ascontiguousarray(picture[ya:yb, xa:xb].transpose(2, 0, 1))
                    )
                    tile = (tile.to(torch_device, torch.float32) / 255.0).to(dtype)[None]
                    answer = network(tile)[0].float().clamp(0.0, 1.0).mul(255.0).round()
                    answer = answer.byte().permute(1, 2, 0).cpu().numpy()
                    oy, ox = (y0 - ya) * scale, (x0 - xa) * scale
                    out[y0 * scale : y1 * scale, x0 * scale : x1 * scale] = answer[
                        oy : oy + (y1 - y0) * scale, ox : ox + (x1 - x0) * scale
                    ]
        return out

    def upscale(image: Image.Image, size: tuple[int, int]) -> Image.Image:
        if size[0] < image.width * SR_MIN_FACTOR and size[1] < image.height * SR_MIN_FACTOR:
            return image.resize(size, Image.Resampling.BICUBIC)
        try:
            big = Image.fromarray(enlarge(np.asarray(image.convert("RGB"))))
        except (RuntimeError, MemoryError) as error:
            if log is not None:
                log(f"The new area was enlarged without the photo model ({error}).")
            return image.resize(size, Image.Resampling.BICUBIC)
        finally:
            if torch_device.type == "mps":
                torch.mps.empty_cache()
            elif torch_device.type == "cuda":
                torch.cuda.empty_cache()
        if big.size == size:
            return big
        resized = big.resize(size, Image.Resampling.LANCZOS)
        big.close()
        return resized

    return upscale


def seam_metric(picture: np.ndarray, add: Expand, strip: int = 16) -> tuple[float, float]:
    """How visible the seam is, worst over the sides that were expanded.

    Returns ``(gradient ratio, colour step)``. The ratio is the mean change across the seam line
    divided by the mean change inside the strips on both sides of it (about 1 when the seam
    cannot be told from the picture); the colour step is the difference of the mean colour of
    the 6 px on either side, in 8-bit levels averaged over the channels."""
    rgb = np.asarray(picture)[..., :3].astype(np.float32)
    canvas_h, canvas_w = rgb.shape[:2]
    width, height = canvas_w - add.left - add.right, canvas_h - add.top - add.bottom
    worst_ratio = worst_step = 0.0
    for side in SIDES:
        added = getattr(add, side)
        if not added:
            continue
        # A view where the seam runs along rows and "inside" is the first axis (down).
        if side == "left":
            view, seam, inside = rgb.transpose(1, 0, 2), add.left, width
        elif side == "right":
            view, seam, inside = rgb[:, ::-1].transpose(1, 0, 2), add.right, width
        elif side == "top":
            view, seam, inside = rgb, add.top, height
        else:
            view, seam, inside = rgb[::-1], add.bottom, height
        reach = min(strip, added, inside)
        if reach < 2:
            continue
        across = np.abs(view[seam] - view[seam - 1]).mean()
        new_side = np.abs(np.diff(view[seam - reach : seam], axis=0)).mean()
        old_side = np.abs(np.diff(view[seam : seam + reach], axis=0)).mean()
        reference = max(0.5 * (new_side + old_side), 0.25)
        worst_ratio = max(worst_ratio, float(across / reference))
        near = min(6, reach)
        step = np.abs(view[seam - near : seam].mean((0, 1)) - view[seam : seam + near].mean((0, 1)))
        worst_step = max(worst_step, float(step.mean()))
    return worst_ratio, worst_step


def run_passes(
    photo: Image.Image,
    expand: object,
    *,
    max_dimension: int,
    run_native: Callable[[Path, Path, tuple[int, int], int, int], None],
    work: Path,
    cancel,
    upscale=None,
) -> Image.Image:
    """Expand ``photo`` in as many passes as the sizes need (at most MAX_PASSES).

    ``run_native(reference_path, result_path, dimensions, index, count)`` runs the model once.
    Raises InterruptedError as soon as ``cancel`` is set, between and after the runs; nothing
    is written by this function itself."""
    from localsr.core.image_edit import edit_dimensions

    add_total = parse_expand(expand, photo.width, photo.height)
    passes = plan_passes(add_total, photo.width, photo.height)
    current = photo
    protected = (0, 0, photo.width, photo.height)
    for index, add in enumerate(passes):
        if cancel.is_set():
            raise InterruptedError("Expanding cancelled.")
        canvas_w, canvas_h = add.canvas(current.width, current.height)
        dimensions = edit_dimensions(canvas_w, canvas_h, max_dimension)
        reference, box = build_reference(current, add, dimensions)
        reference_path, result_path = work / "reference.png", work / f"result_{index}.png"
        reference.save(reference_path)
        run_native(reference_path, result_path, dimensions, index, len(passes))
        if cancel.is_set():
            raise InterruptedError("Expanding cancelled.")
        if not result_path.is_file():
            raise RuntimeError("The editing runtime returned no image.")
        with Image.open(result_path) as answer:
            model = answer.convert("RGB")
        result_path.unlink(missing_ok=True)
        expanded = compose(
            current, add, model, reference, box, upscale=upscale, protected_box=protected
        )
        protected = (
            protected[0] + add.left,
            protected[1] + add.top,
            protected[2] + add.left,
            protected[3] + add.top,
        )
        model.close()
        reference.close()
        if current is not photo:
            current.close()
        current = expanded
    return current


# ---------------------------------------------------------------- the AI marker


def png_with_tag(image: Image.Image) -> bytes:
    """``image`` as a PNG whose XMP says it is a composite with trained algorithmic media."""
    info = PngImagePlugin.PngInfo()
    info.add_text(XMP_KEY, PngImagePlugin.iTXt(_XMP_PACKET, "", ""))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", pnginfo=info)
    return buffer.getvalue()


def _png_chunks(data: bytes):
    position = 8
    while position < len(data):
        length = struct.unpack(">I", data[position : position + 4])[0]
        kind = data[position + 4 : position + 8]
        yield (
            kind,
            data[position + 8 : position + 8 + length],
            data[position : position + 12 + length],
        )
        position += 12 + length


def _tag_png(data: bytes) -> bytes:
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("not a PNG")
    payload = XMP_KEY.encode("latin-1") + b"\0\0\0\0\0" + _XMP_BYTES
    chunk = (
        struct.pack(">I", len(payload))
        + b"iTXt"
        + payload
        + struct.pack(">I", zlib.crc32(b"iTXt" + payload))
    )
    out, placed = [data[:8]], False
    for kind, body, raw in _png_chunks(data):
        if kind == b"iTXt" and body.startswith(XMP_KEY.encode("latin-1") + b"\0"):
            continue  # an older XMP packet: ours replaces it
        out.append(raw)
        if kind == b"IHDR" and not placed:
            out.append(chunk)
            placed = True
    return b"".join(out)


def _tag_jpeg(data: bytes) -> bytes:
    if data[:2] != b"\xff\xd8":
        raise ValueError("not a JPEG")
    header = b"http://ns.adobe.com/xap/1.0/\0"
    segment = b"\xff\xe1" + struct.pack(">H", len(header) + len(_XMP_BYTES) + 2) + header
    segment += _XMP_BYTES
    position = 2
    # After the JFIF / Exif / ICC segments, before anything else.
    while (
        position + 4 <= len(data)
        and data[position] == 0xFF
        and data[position + 1]
        in (
            0xE0,
            0xE1,
            0xE2,
        )
    ):
        length = struct.unpack(">H", data[position + 2 : position + 4])[0]
        if data[position + 1] == 0xE1 and data[position + 4 : position + 4 + len(header)] == header:
            data = data[:position] + data[position + 2 + length :]
            continue
        position += 2 + length
    return data[:position] + segment + data[position:]


def _webp_shape(data: bytes) -> tuple[bool, tuple[int, int]]:
    """Alpha and size of a simple WebP from its first chunk, without decoding it (so no
    decompression-bomb limit applies to a large result). A VP8X file needs neither."""
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP" or len(data) < 30:
        raise ValueError("not a WebP")
    kind, body = data[12:16], data[20:]
    if kind == b"VP8X":
        return False, (1, 1)
    if kind == b"VP8 " and body[3:6] == b"\x9d\x01\x2a":
        width, height = struct.unpack("<HH", body[6:10])
        return False, (width & 0x3FFF, height & 0x3FFF)
    if kind == b"VP8L" and body[:1] == b"\x2f":
        bits = int.from_bytes(body[1:5], "little")
        return bool(bits >> 28 & 1), ((bits & 0x3FFF) + 1, (bits >> 14 & 0x3FFF) + 1)
    raise ValueError("an unknown WebP layout")


def _tag_webp(data: bytes, has_alpha: bool, size: tuple[int, int]) -> bytes:
    if data[:4] != b"RIFF" or data[8:12] != b"WEBP":
        raise ValueError("not a WebP")
    chunks, position = [], 12
    while position + 8 <= len(data):
        kind = data[position : position + 4]
        length = struct.unpack("<I", data[position + 4 : position + 8])[0]
        body = data[position + 8 : position + 8 + length]
        chunks.append((kind, body))
        position += 8 + length + (length & 1)
    chunks = [(kind, body) for kind, body in chunks if kind != b"XMP "]
    if chunks and chunks[0][0] == b"VP8X":
        flags = bytearray(chunks[0][1])
        flags[0] |= 0x04
        chunks[0] = (b"VP8X", bytes(flags))
    else:
        width, height = size
        flags = 0x04 | (0x10 if has_alpha else 0)
        extended = struct.pack("<B3x", flags) + (width - 1).to_bytes(3, "little")
        extended += (height - 1).to_bytes(3, "little")
        chunks.insert(0, (b"VP8X", extended))
    chunks.append((b"XMP ", _XMP_BYTES))
    body = b"WEBP"
    for kind, chunk in chunks:
        body += kind + struct.pack("<I", len(chunk)) + chunk + (b"\0" if len(chunk) & 1 else b"")
    return b"RIFF" + struct.pack("<I", len(body)) + body


def _tag_tiff_in_place(handle: BinaryIO, size: int) -> None:
    """Add the XMP tag (700) to the first image file directory of a classic TIFF, leaving every
    byte of the picture where it is: the XMP and the directory are appended at the end of the
    file and the header points at the new directory. Reads only the header and the directory,
    so a multi-GB TIFF is never held in memory. Raises ValueError, before writing anything,
    for a file that is not a classic TIFF or whose new offsets would not fit 32 bits."""
    handle.seek(0)
    header = handle.read(8)
    order = {b"II": "<", b"MM": ">"}.get(header[:2])
    if order is None or len(header) < 8 or struct.unpack(order + "H", header[2:4])[0] != 42:
        raise ValueError("not a classic TIFF")
    ifd = struct.unpack(order + "I", header[4:8])[0]
    handle.seek(ifd)
    raw_count = handle.read(2)
    if len(raw_count) < 2:
        raise ValueError("the TIFF directory is cut off")
    count = struct.unpack(order + "H", raw_count)[0]
    table = handle.read(12 * count + 4)
    if len(table) < 12 * count + 4:
        raise ValueError("the TIFF directory is cut off")
    entries = [table[12 * index : 12 * index + 12] for index in range(count)]
    entries = [entry for entry in entries if struct.unpack(order + "H", entry[:2])[0] != 700]
    following = table[12 * count :]
    xmp_offset = size + (size & 1)
    after_xmp = xmp_offset + len(_XMP_BYTES)
    new_ifd = after_xmp + (after_xmp & 1)
    entries.append(struct.pack(order + "HHII", 700, 1, len(_XMP_BYTES), xmp_offset))
    entries.sort(key=lambda entry: struct.unpack(order + "H", entry[:2])[0])
    if new_ifd + 2 + 12 * len(entries) + 4 > 0xFFFFFFFF:
        raise ValueError("the TIFF is too close to 4 GiB to take the marker")
    handle.seek(size)
    tail = b"\0" * (xmp_offset - size) + _XMP_BYTES + b"\0" * (new_ifd - after_xmp)
    tail += struct.pack(order + "H", len(entries)) + b"".join(entries) + following
    handle.write(tail)
    handle.seek(4)
    handle.write(struct.pack(order + "I", new_ifd))
    handle.flush()


COMPOSITE_TAG_FORMATS = frozenset({"png", "jpg", "jpeg", "tif", "tiff", "webp"})
# PNG, JPEG and WebP are read and written whole to take the marker; a larger file is saved
# without it (a TIFF takes it in place at any size below 4 GiB).
COMPOSITE_TAG_MAX_BYTES = 1 << 30


def composite_tag_unsupported_note(fmt: str) -> str | None:
    """The sentence for a format that cannot hold the AI marker; ``None`` when it can."""
    kind = fmt.lower().lstrip(".")
    if kind in COMPOSITE_TAG_FORMATS:
        return None
    return (
        f"{kind.upper()} cannot hold the AI marker (XMP DigitalSourceType); "
        "this file does not carry it."
    )


def embed_composite_tag(handle: BinaryIO, fmt: str) -> str | None:
    """Write the AI-composite marker into the staged file open (read and write) as ``handle``.

    The save calls it on its own temporary file before that file gets its final name, so a
    published result is never written again. PNG, JPEG, TIFF and WebP hold it (as XMP), with
    the picture bytes untouched; returns ``None`` then. A format that cannot hold it (HEIC,
    DNG, FITS, or a BigTIFF) is left alone and a sentence says so."""
    kind = fmt.lower().lstrip(".")
    if note := composite_tag_unsupported_note(kind):
        return note
    handle.flush()
    size = os.fstat(handle.fileno()).st_size
    skipped = (
        f"This {kind.upper()} file cannot hold the AI marker (XMP DigitalSourceType); "
        "it is saved without it."
    )
    if kind in ("tif", "tiff"):
        try:
            _tag_tiff_in_place(handle, size)
        except (ValueError, struct.error) as error:
            print(f"AI marker left out of the {kind.upper()} file: {error}", file=sys.stderr)
            return skipped
        return None
    if size > COMPOSITE_TAG_MAX_BYTES:
        # The whole file is read and written again: past this size that costs too much memory.
        print(
            f"AI marker left out of a {size}-byte {kind.upper()} file "
            f"(the limit is {COMPOSITE_TAG_MAX_BYTES} bytes)",
            file=sys.stderr,
        )
        return (
            f"This {kind.upper()} file is too large to take the AI marker "
            "(XMP DigitalSourceType); it is saved without it."
        )
    handle.seek(0)
    data = handle.read()
    if _MARK in data:
        return None
    try:
        if kind == "png":
            tagged = _tag_png(data)
        elif kind in ("jpg", "jpeg"):
            tagged = _tag_jpeg(data)
        else:
            has_alpha, shape = _webp_shape(data)
            tagged = _tag_webp(data, has_alpha, shape)
    except (ValueError, struct.error, IndexError) as error:
        print(f"AI marker left out of the {kind.upper()} file: {error}", file=sys.stderr)
        return skipped
    handle.seek(0)
    handle.write(tagged)
    handle.truncate()
    handle.flush()
    return None
