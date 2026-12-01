"""A photo's output size asked for in pixels or as a print size, instead of a factor.

A job's ``target_size`` is a box in pixels: ``max_width`` and ``max_height`` (at least one), and
``match_orientation`` when the box is a print size (a 20 x 30 cm sheet fits a landscape photo as
30 wide by 20 high). The photo is fitted into the box with its aspect kept and never cropped:
the side that reaches its limit first ends exactly on it. "Long edge N" is the box N x N,
"width W" the box W x nothing, "height H" the box nothing x H.

Every photo of a batch resolves its own size from its own pixels, so a portrait and a
landscape photo asked for a long edge of 3000 px both get 3000 px on their long side.

The measurements behind the choices (how a size between the model's scales is reached) are in
docs/models/target-size.md.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

# The engine feature a host checks before it sends ``target_size`` or ``output_ppi``.
FEATURE = "image_target_size"
MAX_EDGE = 65_535
# The most pixels one output may have; the save needs several copies of it in memory.
MAX_OUTPUT_PIXELS = 1_000_000_000
MIN_PPI = 1
MAX_PPI = 2400
# The largest factor a model run is asked for: beyond it the picture would be resized by more
# than the model enlarged it.
MAX_FACTOR = 16.0
# A target that enlarges the photo by less than 5 % (both sides under 21/20 of the photo's) is
# made by resampling alone: a model run (16 times the pixels on a native x4 model) for a change
# of a few per cent is not worth it. Whole numbers, so the host and the window agree on the
# boundary (a factor of exactly 1.05 runs the model).
MODEL_MIN_NUMERATOR, MODEL_MIN_DENOMINATOR = 21, 20
# The largest side the writer of a format stores, where it is below MAX_EDGE (Pillow refuses a
# WebP above 16383 pixels and a JPEG above 65500); the other formats hold MAX_EDGE.
FORMAT_MAX_EDGE = {"webp": 16_383, "jpg": 65_500, "jpeg": 65_500}
_FORMAT_NAMES = {"webp": "WebP", "jpg": "JPEG", "jpeg": "JPEG"}


class TargetSizeError(ValueError):
    """The size asked for cannot be made."""


@dataclass(frozen=True)
class TargetSize:
    max_width: int | None = None
    max_height: int | None = None
    match_orientation: bool = False

    @classmethod
    def from_request(cls, value: Any) -> TargetSize:
        """The target a job names, checked; a bad one is refused before any work."""
        if not isinstance(value, Mapping):
            raise TargetSizeError("The target size must be an object.")
        unknown = set(value) - {"max_width", "max_height", "match_orientation"}
        if unknown:
            raise TargetSizeError(f"The target size has an unknown field: {sorted(unknown)[0]}.")
        edges = []
        for key in ("max_width", "max_height"):
            edge = value.get(key)
            if edge is not None and (
                isinstance(edge, bool) or not isinstance(edge, int) or not 1 <= edge <= MAX_EDGE
            ):
                raise TargetSizeError(
                    f"The target {key[4:]} must be a whole number from 1 to {MAX_EDGE} pixels."
                )
            edges.append(edge)
        if edges[0] is None and edges[1] is None:
            raise TargetSizeError("The target size needs a width, a height or both.")
        match = value.get("match_orientation", False)
        if not isinstance(match, bool):
            raise TargetSizeError("match_orientation must be true or false.")
        return cls(edges[0], edges[1], match)

    def resolve(self, width: int, height: int) -> tuple[int, int]:
        """The size of a ``width`` x ``height`` photo in this box."""
        if width < 1 or height < 1:
            raise TargetSizeError("The photo has no pixels.")
        box_w, box_h = self.max_width, self.max_height
        if self.match_orientation and box_w is not None and box_h is not None:
            if width == height:
                box_w = box_h = min(box_w, box_h)
            elif (width > height) != (box_w > box_h) and box_w != box_h:
                box_w, box_h = box_h, box_w
        # Whole-number arithmetic, rounding halves up, so the host's and the window's copies of
        # this (Rust, TypeScript) agree to the pixel.
        if box_h is None or (box_w is not None and box_w * height <= box_h * width):
            assert box_w is not None
            out = (box_w, max(1, (2 * height * box_w + width) // (2 * width)))
        else:
            out = (max(1, (2 * width * box_h + height) // (2 * height)), box_h)
        if out[0] > MAX_EDGE or out[1] > MAX_EDGE or out[0] * out[1] > MAX_OUTPUT_PIXELS:
            raise TargetSizeError(
                f"A photo of {width} \N{MULTIPLICATION SIGN} {height} px at "
                f"{out[0]} \N{MULTIPLICATION SIGN} {out[1]} px is larger than LocalSR writes."
            )
        return out


@dataclass(frozen=True)
class TargetPlan:
    """How one photo reaches its target."""

    width: int
    height: int
    # The enlargement the target asks for: the larger of the two side ratios, 1 or less when
    # the target is not larger than the photo.
    factor: float
    # No model runs: the photo is only resized (a target under 5 % larger than the photo, or
    # the photo's size or smaller).
    resample_only: bool
    # The factor for a main model that has a mode of its own at x1, x2 and x4 (Kandinsky
    # ImageSR); None leaves every other model at its native scale.
    model_scale: int | None


def plan_for(target: TargetSize, width: int, height: int) -> TargetPlan:
    """The target size of a photo and the way to it.

    A target under 5 % above the photo's size (or at or under it) runs no model. A larger one runs the main model at
    its own scale and resizes the result to the exact size: down when the model enlarged more
    than the target needs, up (classic resampling) when it enlarged less.
    """
    out_w, out_h = target.resolve(width, height)
    factor = max(out_w / width, out_h / height)
    if factor > MAX_FACTOR:
        raise TargetSizeError(
            f"{out_w} \N{MULTIPLICATION SIGN} {out_h} px is {factor:.0f} times the photo's size; "
            f"the most LocalSR enlarges is {MAX_FACTOR:.0f} times."
        )
    if (
        out_w * MODEL_MIN_DENOMINATOR < width * MODEL_MIN_NUMERATOR
        and out_h * MODEL_MIN_DENOMINATOR < height * MODEL_MIN_NUMERATOR
    ):
        return TargetPlan(out_w, out_h, factor, True, 1)
    return TargetPlan(out_w, out_h, factor, False, model_scale_for(factor))


def model_scale_for(factor: float) -> int:
    """The x2 or x4 mode of a model with modes of its own that serves ``factor``: the smallest
    that reaches it (a larger result is resized down), x4 beyond."""
    return 2 if factor <= 2.0 else 4


def require_format_edges(fmt: Any, width: int, height: int) -> None:
    """Refuse, before any inference, a size the output format cannot store."""
    name = str(fmt).lower()
    limit = FORMAT_MAX_EDGE.get(name)
    if limit is not None and max(width, height) > limit:
        raise TargetSizeError(
            f"A {_FORMAT_NAMES[name]} image holds at most {limit} pixels on a side, and this "
            f"one would be {width} \N{MULTIPLICATION SIGN} {height} px. Choose a smaller size "
            "or another format."
        )


def check_ppi(value: Any) -> int | None:
    """The PPI a job writes into its file, or None when it names none."""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not MIN_PPI <= value <= MAX_PPI:
        raise TargetSizeError(f"The PPI must be a whole number from {MIN_PPI} to {MAX_PPI}.")
    return value
