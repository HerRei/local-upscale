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


def compose(
    photo: Image.Image,
    add: Expand,
    model: Image.Image,
    reference: Image.Image,
    box: tuple[int, int, int, int],
    *,
    upscale: Callable[[Image.Image, tuple[int, int]], Image.Image] | None = None,
) -> Image.Image:
    """The photo on its larger canvas, the new area from ``model``, the photo's pixels exact.

    ``reference`` and ``box`` are what ``build_reference`` gave; ``model`` is what the model
    returned for it. ``upscale`` brings the model's picture to the canvas size (default
    bicubic; the host may pass a super-resolution step)."""
    import cv2

    has_alpha = photo.mode in ("RGBA", "LA") or photo.has_transparency_data
    original = np.asarray(photo.convert("RGBA" if has_alpha else "RGB"))
    height, width = original.shape[:2]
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

    fine = ring_blur(max(2.0, FINE_SIGMA_SHARE * short))
    coarse = np.clip(ring_blur(max(4.0, COARSE_SIGMA_SHARE * short)), -COARSE_LIMIT, COARSE_LIMIT)
    pad = ((y0, model_h - y1), (x0, model_w - x1), (0, 0))
    fields = [np.pad(coarse, pad, mode="edge"), np.pad(fine - coarse, pad, mode="edge")]
    channels = [
        [Image.fromarray(np.ascontiguousarray(field[..., c])) for c in range(3)] for field in fields
    ]

    # 3. The model's picture at the canvas size.
    model_image = Image.fromarray(np.rint(model_f).astype(np.uint8))
    enlarge = upscale or (lambda image, size: image.resize(size, Image.Resampling.BICUBIC))
    enlarged = enlarge(model_image, (canvas_w, canvas_h)).convert("RGB")
    model_image.close()
    out = np.array(enlarged, dtype=np.uint8)
    enlarged.close()

    # 4. Add the correction to the new area, in strips of rows.
    feather = max(FEATHER_MIN, round(FEATHER_SHARE * min(canvas_w, canvas_h)))
    ox0, oy0 = add.left, add.top
    ox1, oy1 = ox0 + width, oy0 + height
    xs = np.arange(canvas_w)
    dx = np.maximum(np.maximum(ox0 - xs, xs - (ox1 - 1)), 0).astype(np.float32)

    def field_rows(parts, top, bottom):
        source = (0.0, top * model_h / canvas_h, float(model_w), bottom * model_h / canvas_h)
        return np.stack(
            [
                np.asarray(
                    channel.resize((canvas_w, bottom - top), Image.Resampling.BILINEAR, box=source),
                    dtype=np.float32,
                )
                for channel in parts
            ],
            axis=-1,
        )

    for top in range(0, canvas_h, CHUNK_ROWS):
        bottom = min(canvas_h, top + CHUNK_ROWS)
        ys = np.arange(top, bottom)
        dy = np.maximum(np.maximum(oy0 - ys, ys - (oy1 - 1)), 0).astype(np.float32)
        distance = np.hypot(dx[None, :], dy[:, None])
        weight = _smoothstep(1.0 - distance / float(feather))
        correction = field_rows(channels[0], top, bottom)
        if weight.any():
            correction += field_rows(channels[1], top, bottom) * weight[..., None]
        view = out[top:bottom].astype(np.float32)
        if tint is not None:
            view = (view @ LUMA)[..., None] + tint
        out[top:bottom] = np.rint(np.clip(view + correction, 0.0, 255.0)).astype(np.uint8)

    # 5. The photo itself, untouched.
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

    kind = device.partition(":")[0]
    if kind == "cuda" and torch.cuda.is_available():
        return torch.device(device)
    if kind == "mps" and torch.backends.mps.is_available():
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
        expanded = compose(current, add, model, reference, box, upscale=upscale)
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
