"""Remove objects: fill the places painted over an object with what could be behind it.

The user paints over each object (the paint bar Dust & scratches uses; the host keeps the
strokes and draws the mask). The paint is split into objects, and each object is filled in a
window around it, one window after another, so a later window sees the earlier fills:

- ``plan_windows``: nearby marks form one object (``MERGE_DISTANCE``). An object gets a square
  window ``CONTEXT`` times its longer side, at least the method's working size and never larger
  than the picture, centred on it and moved inside the picture. A long thin object (a cable, a
  mast) whose window would be much larger than its width is cut into cells along its length,
  each with a window of the working size at full resolution.
- A fill method completes the window (``classic``, ``gan`` or ``generative``, below). The
  learned methods work at their own size: the window is reduced to it, filled, and its fill
  enlarged again, so the photo keeps its full resolution everywhere outside the object.
- ``paste``: the fill replaces the painted pixels; outside them it fades into the photo over a
  band of ``feather`` pixels (the learned methods are given the paint grown by that band as
  their hole, so the band is theirs to blend). No pixel farther from the paint changes.

The methods:

- ``classic``: no model. Patches copied from the rest of the window (``exemplar_fill``,
  Wexler et al. with PatchMatch), at full resolution, so the fill has the photo's own grain.
- ``gan``: MI-GAN (the Dust & scratches model, ONNX Runtime on the CPU) at 512 px.
- ``generative``: a diffusion inpainting model in the editing runtime (``remove_generative``).
  It can make several variations, one per seed.

``auto`` picks by the object's thickness (``choose_method``).
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field

import numpy as np

from localsr.core.exemplar_fill import exemplar_fill, hole_thickness

STEP_ID = "remove"
FEATURE = "image_remove_objects"
# The engine lists these when it can run the method's model: MI-GAN for the GAN fill (the
# registry's optional-model feature, the step's feature with `_model` appended), and the
# editing runtime for the generative fill.
GAN_FEATURE = "image_remove_objects_model"
GENERATIVE_FEATURE = "image_remove_objects_generative"
METHODS = ("auto", "classic", "gan", "generative")
MAX_VARIATIONS = 3

# Marks this close (pixels) belong to one object.
MERGE_DISTANCE = 24
# A window is this many times the object's longer side.
CONTEXT = 2.0
# Working sizes: MI-GAN's own; the generative model's (remove_generative.WORK_SIDE); the classic
# fill's smallest window.
GAN_SIDE = 512
CLASSIC_SIDE = 256
# The classic fill works at full resolution up to this many hole pixels; a larger hole is
# filled on a reduced window (its fill then has less grain than the photo).
CLASSIC_MAX_HOLE = 600_000
# An object at least this many times longer than thick is cut into cells of the working size.
THIN_RATIO = 4.0
# The band (pixels, at the photo's size) over which a reduced fill fades into the photo: this
# share of the window's reduction, at least FEATHER_MIN.
FEATHER_MIN = 3
FEATHER_SCALE = 3.0


@dataclass(frozen=True, slots=True)
class Window:
    """One fill: the box of its object's paint and the window around it (x0, y0, x1, y1)."""

    marks: tuple[int, int, int, int]
    box: tuple[int, int, int, int]
    thickness: float


@dataclass
class RemoveResult:
    """The picture with the objects removed (float32, height x width x channels), and for a
    generative fill with variations, the other variations' pictures (seed, picture)."""

    picture: np.ndarray
    method: str
    windows: int = 0
    variations: list[tuple[int, np.ndarray]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


WindowFill = Callable[[np.ndarray, np.ndarray, int], np.ndarray]
"""``fill(window, hole, seed)``: ``window`` float32 0..1 (h x w x 3), ``hole`` bool (h x w);
returns the filled window, same shape."""


def _components(mask: np.ndarray) -> list[tuple[np.ndarray, tuple[int, int, int, int]]]:
    """Groups of marks closer than MERGE_DISTANCE: each group's paint and its box."""
    import cv2

    near = cv2.dilate(
        mask.astype(np.uint8), np.ones((MERGE_DISTANCE + 1, MERGE_DISTANCE + 1), np.uint8)
    )
    count, labels, stats, _ = cv2.connectedComponentsWithStats(near, connectivity=8)
    groups = []
    for index in range(1, count):
        left, top, width, height = (int(value) for value in stats[index][:4])
        paint = mask[top : top + height, left : left + width] & (
            labels[top : top + height, left : left + width] == index
        )
        ys, xs = np.nonzero(paint)
        if not len(ys):
            continue
        box = (
            left + int(xs.min()),
            top + int(ys.min()),
            left + int(xs.max()) + 1,
            top + int(ys.max()) + 1,
        )
        groups.append((paint[ys.min() : ys.max() + 1, xs.min() : xs.max() + 1], box))
    return groups


def window_around(
    marks: tuple[int, int, int, int], side: int, width: int, height: int
) -> tuple[int, int, int, int]:
    """A window of ``side`` px (each side at most the picture's) centred on ``marks`` and moved
    inside the picture."""
    x0, y0, x1, y1 = marks
    side_x, side_y = min(side, width), min(side, height)
    left = int(np.clip((x0 + x1) // 2 - side_x // 2, 0, width - side_x))
    top = int(np.clip((y0 + y1) // 2 - side_y // 2, 0, height - side_y))
    return left, top, left + side_x, top + side_y


def plan_windows(mask: np.ndarray, work_side: int) -> tuple[Window, ...]:
    """The windows that fill ``mask`` (bool) for a method working at ``work_side`` px, top to
    bottom and left to right."""
    height, width = mask.shape
    windows: list[Window] = []
    for paint, box in _components(mask):
        x0, y0, x1, y1 = box
        longer = max(x1 - x0, y1 - y0)
        thickness = hole_thickness(paint)
        if longer > work_side and longer >= THIN_RATIO * max(thickness, 1.0):
            # A long thin object: cells along it, each with a window of the working size.
            cell = max(work_side // 2, 1)
            for top in range(0, y1 - y0, cell):
                for left in range(0, x1 - x0, cell):
                    part = paint[top : top + cell, left : left + cell]
                    ys, xs = np.nonzero(part)
                    if not len(ys):
                        continue
                    marks = (
                        x0 + left + int(xs.min()),
                        y0 + top + int(ys.min()),
                        x0 + left + int(xs.max()) + 1,
                        y0 + top + int(ys.max()) + 1,
                    )
                    windows.append(
                        Window(marks, window_around(marks, work_side, width, height), thickness)
                    )
            continue
        side = max(work_side, int(math.ceil(CONTEXT * longer)))
        windows.append(Window(box, window_around(box, side, width, height), thickness))
    windows.sort(key=lambda window: (window.marks[1], window.marks[0]))
    return tuple(windows)


def feather_weight(hole: np.ndarray, band: int) -> np.ndarray:
    """1 on the hole, falling smoothly to 0 at ``band`` px outside it (float32)."""
    import cv2

    if band <= 0:
        return hole.astype(np.float32)
    outside = cv2.distanceTransform((~hole).astype(np.uint8), cv2.DIST_L2, 3)
    ramp = np.clip(1.0 - outside / float(band + 1), 0.0, 1.0)
    # Smoothstep, so the fade has no visible edge of its own.
    return (ramp * ramp * (3.0 - 2.0 * ramp)).astype(np.float32)


def grow(hole: np.ndarray, band: int) -> np.ndarray:
    import cv2

    if band <= 0:
        return hole.copy()
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * band + 1, 2 * band + 1))
    return cv2.dilate(hole.astype(np.uint8), kernel) > 0


# The ring around a learned fill's hole whose difference to the photo is carried into the hole
# (``match_tone``), and the size the difference is smoothed at.
TONE_RING = 6
TONE_SIDE = 256


def match_tone(fill: np.ndarray, window: np.ndarray, hole: np.ndarray) -> np.ndarray:
    """``fill`` with its colour brought to the photo's at the hole's edge.

    A learned fill comes back through the model's own colour path (an autoencoder, a reduced
    window), so a whole fill can sit a few levels lighter or darker than the photo, which shows
    as a patch. The difference photo - fill on a ring of TONE_RING pixels just outside the hole
    is continued into the hole as a smooth field (OpenCV's Telea inpainting of the difference,
    at TONE_SIDE px) and added to the fill. Fine detail stays the model's."""
    import cv2

    height, width = hole.shape
    ring = grow(hole, TONE_RING) & ~hole
    if not ring.any() or not hole.any():
        return fill
    small_w, small_h = work_size(width, height, TONE_SIDE)
    difference = resize((window - fill).astype(np.float32), small_w, small_h)
    small_hole = resize((~ring).astype(np.float32), small_w, small_h) > 0
    if small_hole.all():
        return fill
    unknown = small_hole.astype(np.uint8) * 255
    smooth = np.empty_like(difference)
    for channel in range(difference.shape[2]):
        # 32768 is no difference, so an exact fill stays exact.
        levels = np.rint(np.clip(difference[..., channel], -1.0, 1.0) * 32767.0 + 32768.0)
        filled = cv2.inpaint(levels.astype(np.uint16), unknown, 5, cv2.INPAINT_TELEA)
        smooth[..., channel] = (filled.astype(np.float32) - 32768.0) / 32767.0
    field = resize(smooth, width, height)
    return fill + field * grow(hole, TONE_RING)[..., None]


def paste(picture: np.ndarray, fill: np.ndarray, box, weight: np.ndarray) -> None:
    """Blend ``fill`` into ``picture`` (in place) at ``box`` with ``weight``."""
    left, top, right, bottom = box
    view = picture[top:bottom, left:right]
    view[...] = view + (fill - view) * weight[..., None]


def resize(pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    import cv2

    if pixels.shape[1] == width and pixels.shape[0] == height:
        return pixels
    shrink = width < pixels.shape[1]
    out = cv2.resize(
        pixels,
        (width, height),
        interpolation=cv2.INTER_AREA if shrink else cv2.INTER_CUBIC,
    )
    return out if out.ndim == pixels.ndim else out[..., None]


def work_size(width: int, height: int, side: int, multiple: int = 1) -> tuple[int, int]:
    """The size a window is reduced to so its longer side is ``side`` (never enlarged),
    rounded to ``multiple``."""
    scale = min(1.0, side / max(width, height))
    return (
        max(multiple, int(round(width * scale / multiple)) * multiple),
        max(multiple, int(round(height * scale / multiple)) * multiple),
    )


def band_for(window: tuple[int, int, int, int], side: int) -> int:
    """The fade band of a fill made at ``side`` px for this window."""
    left, top, right, bottom = window
    reduction = max(right - left, bottom - top) / float(side)
    return max(FEATHER_MIN, int(round(FEATHER_SCALE * max(reduction, 1.0))))


# --- methods -----------------------------------------------------------------------------------


def classic_fill(check_cancelled: Callable[[], None] = lambda: None) -> WindowFill:
    """The exemplar fill at full resolution, or on a reduced window for a hole larger than
    CLASSIC_MAX_HOLE pixels."""

    def fill(window: np.ndarray, hole: np.ndarray, seed: int) -> np.ndarray:
        height, width = hole.shape
        pixels = int(hole.sum())
        if pixels <= CLASSIC_MAX_HOLE:
            return exemplar_fill(window, hole, seed=seed, check_cancelled=check_cancelled)
        scale = math.sqrt(CLASSIC_MAX_HOLE / pixels)
        small_w, small_h = max(1, int(width * scale)), max(1, int(height * scale))
        small = resize(window, small_w, small_h)
        small_hole = resize(hole.astype(np.float32), small_w, small_h) > 0
        filled = exemplar_fill(small, small_hole, seed=seed, check_cancelled=check_cancelled)
        return resize(filled, width, height)

    return fill


def gan_fill(session_fill: Callable[[np.ndarray, np.ndarray], np.ndarray]) -> WindowFill:
    """MI-GAN on a window reduced to GAN_SIDE px. ``session_fill(window8, hole)`` is
    ``repair.MiganFill`` (uint8 in and out; it grows the hole by a few pixels itself)."""

    def fill(window: np.ndarray, hole: np.ndarray, _seed: int) -> np.ndarray:
        height, width = hole.shape
        small_w, small_h = work_size(width, height, GAN_SIDE)
        small = resize(window, small_w, small_h)
        small_hole = resize(hole.astype(np.float32), small_w, small_h) > 0
        eight = np.rint(np.clip(small, 0.0, 1.0) * 255.0).astype(np.uint8)
        if eight.shape[2] == 1:
            eight = np.repeat(eight, 3, axis=2)
        result = session_fill(np.ascontiguousarray(eight), small_hole).astype(np.float32) / 255.0
        if window.shape[2] == 1:
            result = result.mean(axis=2, keepdims=True)
        return resize(result, width, height)

    return fill


# What ``auto`` picks, by the object's thickness (twice its largest distance from the unpainted
# pixels) at the photo's size. Measured on 8 CC0 photos with discs cut where the photo is known
# (2 per photo and size, filled through this module, error against the photo): the classic fill
# was closer than MI-GAN in 16 of 16 discs of 16 px, 15/16 at 32 px and 14/16 at 48 px, and only
# in 10-11 of 16 from 64 to 160 px (median error 18.8 against 19.0 levels at 64 px). On real
# objects (signs, cars, people) the classic fill copied other objects of the photo into the hole
# or left flat patches, so thicker objects go to the learned fill.
AUTO_CLASSIC_THICKNESS = 48


def choose_method(thickness: float, available: tuple[str, ...]) -> str:
    """The method ``auto`` uses for an object of this thickness, among the ``available``
    ones (classic is always available)."""
    if thickness <= AUTO_CLASSIC_THICKNESS or available == ("classic",):
        return "classic"
    for method in ("generative", "gan"):
        if method in available:
            return method
    return "classic"


def method_side(method: str, generative_side: int) -> int:
    return {"classic": CLASSIC_SIDE, "gan": GAN_SIDE}.get(method, generative_side)


def remove_objects(
    picture: np.ndarray,
    mask: np.ndarray,
    *,
    method: str,
    fills: dict[str, WindowFill],
    generative_side: int = 512,
    seed: int = 0,
    variations: int = 1,
    check_cancelled: Callable[[], None] = lambda: None,
    report: Callable[[int, int], None] | None = None,
) -> RemoveResult:
    """``picture`` (float32 0..1, height x width x channels) with the painted ``mask`` (bool)
    filled. ``fills`` holds the methods this engine can run (``classic`` at least).

    ``method`` is one of METHODS; ``auto`` chooses per object (``choose_method``). A generative
    fill with ``variations`` > 1 makes that many pictures, the n-th with ``seed + n``; the first
    is the result, the others come back in ``variations``.
    """
    if method not in METHODS:
        raise ValueError(f"Unknown removal method {method!r}.")
    if method != "auto" and method not in fills:
        raise ValueError(f"This engine cannot remove objects with the {method} method.")
    if not 1 <= variations <= MAX_VARIATIONS:
        raise ValueError(f"Variations must be 1 to {MAX_VARIATIONS}.")
    mask = mask.astype(bool)
    if not mask.any():
        raise ValueError("Paint over the objects to remove first.")
    available = tuple(name for name in ("classic", "gan", "generative") if name in fills)
    planned: list[tuple[Window, str]] = []
    if method == "auto":
        # Each object (a group of nearby marks) goes to the method its thickness asks for, and
        # each method's objects get that method's windows.
        by_method: dict[str, np.ndarray] = {}
        for paint, box in _components(mask):
            chosen = choose_method(hole_thickness(paint), available)
            x0, y0, x1, y1 = box
            target = by_method.setdefault(chosen, np.zeros_like(mask))
            target[y0:y1, x0:x1] |= paint
        for name, part in by_method.items():
            planned += [
                (window, name) for window in plan_windows(part, method_side(name, generative_side))
            ]
        planned.sort(key=lambda item: (item[0].marks[1], item[0].marks[0]))
    else:
        planned = [
            (window, method) for window in plan_windows(mask, method_side(method, generative_side))
        ]
    count = variations if any(name == "generative" for _w, name in planned) else 1
    outs = [picture.astype(np.float32, copy=True) for _ in range(count)]
    todo = mask.copy()
    total = len(planned)
    if report is not None:
        report(0, total)
    runs = 0
    used = {name for _w, name in planned}
    for index, (window, name) in enumerate(planned):
        check_cancelled()
        left, top, right, bottom = window.box
        x0, y0, x1, y1 = window.marks
        if not todo[y0:y1, x0:x1].any():
            if report is not None:
                report(index + 1, total)
            continue
        hole = todo[top:bottom, left:right].copy()
        side = method_side(name, generative_side)
        band = 0 if name == "classic" else band_for(window.box, side)
        model_hole = grow(hole, band)
        weight = feather_weight(hole, band)
        filled = None
        for variant in range(count):
            # Only a generative fill varies with the seed; the others are filled once and the
            # same fill goes into every variation.
            if filled is None or name == "generative":
                crop = np.ascontiguousarray(outs[variant][top:bottom, left:right])
                filled = fills[name](crop, model_hole, seed + variant)
                if filled.shape != crop.shape:
                    raise ValueError(
                        f"The {name} fill returned {filled.shape} for a {crop.shape} window."
                    )
                if name != "classic":
                    filled = match_tone(filled, crop, model_hole)
                filled = np.clip(filled, 0.0, 1.0)
            paste(outs[variant], filled, window.box, weight)
        todo[top:bottom, left:right] &= ~hole
        runs += 1
        if report is not None:
            report(index + 1, total)
    chosen = method if method != "auto" else "+".join(sorted(used)) or "classic"
    result = RemoveResult(outs[0], chosen, windows=runs)
    result.variations = [(seed + n, outs[n]) for n in range(1, count)]
    return result
