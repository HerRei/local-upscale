"""Bounded result previews that remain responsive during a long inference."""

import base64
import io
import json
import math
import os
import subprocess
import sys
import threading
import warnings
from collections import OrderedDict
from dataclasses import replace

from localsr.core.image_formats import (
    PILLOW_INPUT_FORMATS,
    is_fits_input,
    is_system_decoded,
    needs_raw_grey_tiff_decode,
)
from localsr.protocol.messages import PreviewFailed, PreviewReady


def open_result_image(path, *, fits_stretch="auto"):
    """Open an export: macOS decodes HEIC; the codec-only child avoids loading the engine."""
    if is_fits_input(path):
        from PIL import Image

        from localsr.core.fits_io import fits_display_rgb, read_fits

        fits_img = read_fits(path)
        return Image.fromarray(fits_display_rgb(fits_img, stretch=fits_stretch))
    if is_system_decoded(path):
        from localsr.core.image_io import open_image

        return open_image(path)
    if _is_dng(path):
        from localsr.core.image_io import open_dng_result

        return open_dng_result(path)
    from PIL import Image

    opened = Image.open(path, formats=PILLOW_INPUT_FORMATS)
    if _is_signed_tiff_image(opened):
        opened.close()
        raise OSError("Signed integer TIFF is not supported.")
    return opened


def expand_keyed_png(opened, path):
    """Expand a 16-bit PNG colour key before reducing its samples to 8 bits."""
    if opened.format == "PNG" and "transparency" in opened.info:
        with open(path, "rb") as file:
            header = file.read(25)
        if len(header) == 25 and header[24] == 16:
            # Pillow narrows RGB to 8 bits before comparing a 16-bit tRNS
            # key, and clips wide grey. Decode the key at its native depth.
            import numpy as np
            from PIL import Image

            from localsr.core.image_io_16bit import read_png_16

            decoded = read_png_16(path)
            if decoded is not None and decoded[1] in (4, 6):
                image = Image.fromarray((decoded[0] >> 8).astype(np.uint8))
                image.info.update(opened.info)
                image.info.pop("transparency", None)
                return image
    return opened


def _is_dng(path):
    return str(path).lower().endswith(".dng")


def _is_signed_tiff_image(image):
    if image.format != "TIFF":
        return False
    raw_format = getattr(image, "tag_v2", {}).get(339)
    if isinstance(raw_format, tuple):
        return 2 in raw_format
    return raw_format == 2


def wide_grey_parameters(image):
    """Sample depth and polarity for a Pillow wide-greyscale image."""
    tags = getattr(image, "tag_v2", {})
    bits = tags.get(258, 16)
    if isinstance(bits, tuple):
        bits = bits[0]
    return bits if isinstance(bits, int) and 8 < bits <= 32 else 16, tags.get(262) == 0


def _needs_tifffile_display(image):
    if image.format != "TIFF" or image.mode == "F":
        return False
    tags = getattr(image, "tag_v2", {})
    photometric = tags.get(262)
    if image.mode == "CMYK" or photometric not in (None, 0, 1, 2):
        return False
    orientation = int(image.getexif().get(274, 1) or 1)
    if needs_raw_grey_tiff_decode(image, orientation):
        return True
    raw_bits = tags.get(258)
    has_wide = (isinstance(raw_bits, int) and raw_bits > 8) or (
        isinstance(raw_bits, tuple) and any(isinstance(b, int) and b > 8 for b in raw_bits)
    )
    if not has_wide:
        return False
    if image.mode.startswith("I;16") and orientation in (5, 6, 7, 8):
        return True
    if tags.get(284) == 2:
        return True
    bits, _ = wide_grey_parameters(image)
    return bits > 16


def orient_for_display(image, path):
    """Orient a picture, including Pillow's wide-TIFF decode edge cases."""
    from PIL import Image, ImageOps

    orientation = int(image.getexif().get(274, 1) or 1)
    if _needs_tifffile_display(image):
        import numpy as np

        from localsr.core.image_io_16bit import apply_exif_orientation, read_tiff_16

        pixels = apply_exif_orientation(read_tiff_16(path), orientation)
        narrowed = np.clip(np.rint(pixels.astype(np.float64) * (255.0 / 65535.0)), 0, 255).astype(
            np.uint8
        )
        if narrowed.ndim == 2:
            result = Image.fromarray(narrowed)
        else:
            mode = {2: "LA", 3: "RGB", 4: "RGBA"}[narrowed.shape[2]]
            result = Image.fromarray(narrowed, mode=mode)
        if image.info.get("icc_profile"):
            result.info["icc_profile"] = image.info["icc_profile"]
        return result
    return ImageOps.exif_transpose(image)


def display_wide_grey(image, bits=16, miniswhite=False, peak=None):
    """Narrow wide grey samples by scaling, rather than Pillow's clipping."""
    if image.mode not in ("I", "I;16", "I;16L", "I;16B", "I;16N", "F"):
        return image
    import numpy as np
    from PIL import Image

    pixels = np.asarray(image)
    if image.mode == "I" and bits > 16 and pixels.dtype == np.int32:
        pixels = pixels.view(np.uint32)
        peak = float(pixels.max())
    else:
        peak = float(pixels.max()) if peak is None else peak
    if image.mode == "F":
        maximum = 1 if peak <= 1.001 else 255 if peak <= 255.001 else 65535
    elif image.mode == "I" and bits <= 16 and peak <= 255:
        maximum = 255
    else:
        maximum = (1 << bits) - 1
    result = np.empty(pixels.shape, dtype=np.uint8)
    work_dtype = np.float64 if bits > 16 else np.float32
    for top in range(0, pixels.shape[0], 256):
        values = pixels[top : top + 256].astype(work_dtype)
        if miniswhite:
            values = maximum - values
        result[top : top + 256] = np.clip(np.rint(values * (255.0 / maximum)), 0, 255).astype(
            np.uint8
        )
    narrowed = Image.fromarray(result)
    narrowed.info.update(image.info)
    return narrowed


def _render_dng_preview(path, maximum):
    """A preview of a saved DNG: LibRaw develops it (its own thumbnail is 256 pixels wide)."""
    from PIL import Image

    from localsr.core.image_io import open_dng_result

    pixels, width, height = open_dng_result(path, max_dimension=maximum)
    image = Image.fromarray(pixels)
    image.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
    encoded = io.BytesIO()
    image.save(encoded, format="JPEG", quality=82, optimize=True)
    return PreviewReady(
        image_path=path,
        width=width,
        height=height,
        jpeg_base64=base64.b64encode(encoded.getvalue()).decode("ascii"),
        preview_width=image.width,
        preview_height=image.height,
    )


def _render_fits_preview(path, maximum, fits_stretch="auto"):
    """A display preview of a FITS file, stretched when requested and linear."""
    from PIL import Image

    from localsr.core.fits_io import fits_display_rgb, read_fits

    fits_img = read_fits(path)
    width, height = fits_img.header.width, fits_img.header.height
    image = Image.fromarray(fits_display_rgb(fits_img, stretch=fits_stretch))
    image.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
    encoded = io.BytesIO()
    image.save(encoded, format="JPEG", quality=82, optimize=True)
    return PreviewReady(
        image_path=path,
        width=width,
        height=height,
        jpeg_base64=base64.b64encode(encoded.getvalue()).decode("ascii"),
        preview_width=image.width,
        preview_height=image.height,
    )


def render_result_preview(data):
    from PIL import Image, ImageOps

    path = str(data.get("image_path", ""))
    try:
        maximum = max(64, min(2048, int(data.get("max_dimension", 1600))))
        if is_fits_input(path):
            return _render_fits_preview(path, maximum, str(data.get("fits_stretch") or "auto"))
        if _is_dng(path):
            return _render_dng_preview(path, maximum)
        with open_result_image(path) as opened:
            width, height = opened.size
            orientation = int(opened.getexif().get(274, 1) or 1)
            already_swapped = opened.format == "TIFF" and getattr(opened, "tag_v2", {}).get(
                274
            ) in (5, 6, 7, 8)
            if orientation in (5, 6, 7, 8) and not already_swapped:
                width, height = height, width
            # JPEG can downsample during decode. Other formats keep a single
            # byte image, without allocating a full-resolution float tensor or
            # touching the inference device and its allocator.
            opened.draft("RGB", (maximum, maximum))
            # Expand PNG colour-key transparency before resizing or conversion;
            # otherwise interpolation or an ICC transform changes the key pixels.
            image = expand_keyed_png(opened, path)
            if _needs_tifffile_display(opened):
                image = orient_for_display(opened, path)
            elif image.mode in ("I", "I;16", "I;16L", "I;16B", "I;16N", "F"):
                bits, miniswhite = wide_grey_parameters(opened)
                image = display_wide_grey(orient_for_display(image, path), bits, miniswhite)
            if image.mode in ("1", "L", "RGB") and "transparency" in image.info:
                image = image.convert("LA" if image.mode in ("1", "L") else "RGBA")
            image.thumbnail((maximum, maximum), Image.Resampling.LANCZOS)
            return _preview_message(ImageOps.exif_transpose(image), path, width, height)
    except Image.DecompressionBombError:
        # A normal camera photo enlarged 4× can exceed Pillow's input limit.
        # These are completed, host-authorized exports. Decode them separately
        # so the input decoder's limit stays intact, including during inference.
        return _render_large_result(data)
    except Exception as error:  # noqa: BLE001 - a bad preview must not stop the worker
        return PreviewFailed(image_path=path, error_message=str(error))


def _preview_message(image, path, width, height):
    """The preview of a picture already reduced to the preview's size: shown in sRGB, as a
    JPEG, or a PNG when the picture has transparency."""
    profile = image.info.get("icc_profile")
    transparent = image.mode in ("RGBA", "LA", "PA") or (
        image.mode == "P" and "transparency" in image.info
    )
    alpha = None
    if transparent:
        with_alpha = image.convert("LA" if image.mode == "LA" else "RGBA")
        alpha = with_alpha.getchannel("A")
        image = with_alpha.convert("L" if image.mode == "LA" else "RGB")
    if profile:
        from PIL import ImageCms

        try:
            source_img = image.convert("RGB") if image.mode == "P" else image
            image = ImageCms.profileToProfile(
                source_img,
                ImageCms.ImageCmsProfile(io.BytesIO(profile)),
                ImageCms.createProfile("sRGB"),
                outputMode="RGB",
            )
        except (ImageCms.PyCMSError, OSError, ValueError) as error:
            warnings.warn(f"Invalid preview ICC profile: {error}", RuntimeWarning, stacklevel=2)
    image = image.convert("RGB")
    if alpha is not None:
        image.putalpha(alpha)
    from localsr.core.live_preview import encode_picture

    return PreviewReady(
        image_path=path,
        width=width,
        height=height,
        # PNG when the picture has transparency, else JPEG (the field keeps its name).
        jpeg_base64=encode_picture(image, 82),
        preview_width=image.width,
        preview_height=image.height,
    )


def thumbnail_size(width, height, maximum):
    """The size Image.thumbnail((maximum, maximum)) gives a width x height picture."""
    if maximum >= width and maximum >= height:
        return width, height
    aspect = width / height

    def round_aspect(number, key):
        return max(min(math.floor(number), math.ceil(number), key=key), 1)

    if 1 >= aspect:
        return round_aspect(maximum * aspect, key=lambda n: abs(aspect - n / maximum)), maximum
    return maximum, round_aspect(
        maximum / aspect, key=lambda n: 0 if n == 0 else abs(aspect - maximum / n)
    )


# Lossless 8-bit files decode to the pixels they were written from, so their preview can be
# made from those pixels before the file is complete.
PICTURE_PREVIEW_FORMATS = frozenset({"png", "tif", "tiff"})


def picture_preview(picture, path, maximum, icc_profile=None):
    """The preview render_result_preview makes of a lossless 8-bit export, made from the
    picture (RGB or RGBA, upright) the export is written from: a Pillow picture or a
    PlanesPicture. The picture is not changed."""
    from PIL import Image

    maximum = max(64, min(2048, int(maximum)))
    width, height = picture.size
    size = thumbnail_size(width, height, maximum)
    if not isinstance(picture, Image.Image):
        # A large PNG result written from its planes (core/png_writer.PlanesPicture).
        reduced = picture.reduced(size)
    elif size != picture.size:
        reduced = picture.resize(size, Image.Resampling.LANCZOS, reducing_gap=2.0)
    else:
        reduced = picture.copy()
    reduced.info = {"icc_profile": icc_profile} if icc_profile else {}
    return _preview_message(reduced, str(path), width, height)


def _render_large_result(data):
    command = [sys.executable]
    if not getattr(sys, "frozen", False):
        command += ["-m", "localsr.worker"]
    command += ["--large-result-preview"]
    options = {}
    if os.name == "nt":
        options["creationflags"] = subprocess.CREATE_NO_WINDOW
    try:
        result = subprocess.run(
            command,
            input=json.dumps(data),
            capture_output=True,
            text=True,
            timeout=180,
            **options,
        )
        if result.returncode:
            raise OSError(
                "The image preview could not be decoded. Your saved image is still available."
            )
        message = json.loads(result.stdout)
        if message["type"] == "preview_ready":
            return PreviewReady(**message["data"])
        return PreviewFailed(**message["data"])
    except subprocess.TimeoutExpired:
        return PreviewFailed(
            image_path=str(data.get("image_path", "")),
            error_message="The preview is taking too long. Your saved image is still available.",
            error_code="errors.worker.previewTimeout",
        )
    except (OSError, ValueError, KeyError, TypeError) as error:
        return PreviewFailed(image_path=str(data.get("image_path", "")), error_message=str(error))


def large_result_main():
    """Codec-only child for completed exports, never for source image imports."""
    from PIL import Image

    # This setting belongs only to this short-lived process. The worker retains
    # Pillow's default checks and receives only a JPEG of at most 2048×2048.
    Image.MAX_IMAGE_PIXELS = None
    message = render_result_preview(json.load(sys.stdin))
    print(message.to_json(), flush=True)


# Pending requests are kept per purpose: the two sides of the selected pair,
# a selection from a host without pair slots, and the automatic preview of a
# job that just finished. Earlier keys are decoded first.
_PAIR_SLOTS = ("showing", "against")
_COMPARE_SLOTS = ("slot1", "slot2", "slot3", "slot4")
_PENDING_ORDER = (*_COMPARE_SLOTS, *_PAIR_SLOTS, "selected", "automatic")
# The selected pair plus the automatic preview, which is often one of them.
_CACHE_SIZE = 5
# Encoded JPEG bytes retained by the worker, independently of image dimensions.
_CACHE_BYTES = 16 * 1024 * 1024


def _generation(data):
    try:
        return max(0, int(data.get("generation", 0)))
    except (TypeError, ValueError):
        return 0


class ResultPreviewService:
    """One decoder, the latest desired pair and an independent completion slot."""

    def __init__(self, emit):
        self.emit = emit
        self.condition = threading.Condition()
        self.pending = {}
        self.closed = False
        self.thread = None
        self.cache = OrderedDict()
        self.generations = {"pair": 0, "compare": 0}
        # The latest photo job's finished picture, as (job_id, preview), before and after
        # its file is saved (ResultPicturePreview in worker/image_job.py).
        self.result = None

    def submit(self, data):
        if not isinstance(data, dict):
            self.emit(
                PreviewFailed(image_path="", error_message="Preview request must be an object.")
            )
            return
        job_id = data.get("job_id")
        if isinstance(job_id, str) and job_id:
            self._answer_result(job_id)
            return
        with self.condition:
            if self.closed:
                return
            if not data.get("comparison", False):
                key = "automatic"
            elif data.get("slot") in (*_PAIR_SLOTS, *_COMPARE_SLOTS):
                key = data["slot"]
                group = "pair" if key in _PAIR_SLOTS else "compare"
                slots = _PAIR_SLOTS if group == "pair" else _COMPARE_SLOTS
                generation = _generation(data)
                # A newer pair replaces both sides of an older one, including
                # a side the newer pair does not need decoded again.
                if generation < self.generations[group]:
                    return
                if generation > self.generations[group]:
                    self.generations[group] = generation
                    for slot in slots:
                        self.pending.pop(slot, None)
            else:
                key = "selected"
            self.pending[key] = dict(data)
            if self.thread is None:
                self.thread = threading.Thread(target=self._run, name="result-preview", daemon=True)
                self.thread.start()
            self.condition.notify()

    def offer(self, job_id, message):
        """The finished picture of a job, whose file may not exist yet: a request with that
        job_id is answered from it until the next job's picture replaces it."""
        with self.condition:
            self.result = (job_id, message)

    def withdraw(self, job_id):
        """A job whose file was not saved: its picture is no longer offered."""
        with self.condition:
            if self.result is not None and self.result[0] == job_id:
                self.result = None

    def _answer_result(self, job_id):
        with self.condition:
            result = self.result if self.result is not None and self.result[0] == job_id else None
        if result is None:
            self.emit(
                PreviewFailed(
                    image_path="",
                    error_message="That result's picture is no longer available.",
                    job_id=job_id,
                    error_code="errors.worker.resultPictureUnavailable",
                )
            )
            return
        # No path: the picture belongs to the job, and its file is not known to be saved.
        self.emit(replace(result[1], image_path="", job_id=job_id))

    def remember(self, message, max_dimension):
        """Keep the preview of a file that is complete and in place, made from the pixels it
        was written from (picture_preview), under the key a request for that file finds."""
        try:
            stat = os.stat(message.image_path)
        except OSError:
            return
        key = (
            message.image_path,
            max_dimension,
            stat.st_mtime_ns,
            stat.st_ctime_ns,
            stat.st_size,
        )
        with self.condition:
            self._keep(key, message)

    def _keep(self, key, message):
        self.cache[key] = message
        self.cache.move_to_end(key)
        while (
            len(self.cache) > _CACHE_SIZE
            or sum(len(item.jpeg_base64) for item in self.cache.values()) > _CACHE_BYTES
        ):
            self.cache.popitem(last=False)

    def close(self):
        with self.condition:
            self.closed = True
            self.pending.clear()
            self.condition.notify_all()
        if self.thread is not None:
            self.thread.join(timeout=2)

    def _run(self):
        while True:
            with self.condition:
                self.condition.wait_for(lambda: self.closed or bool(self.pending))
                if self.closed:
                    return
                key = next(key for key in _PENDING_ORDER if key in self.pending)
                data = self.pending.pop(key)
            # Invalidate a cached preview when its file changes.
            try:
                stat = os.stat(str(data.get("image_path", "")))
                cache_key = (
                    data.get("image_path"),
                    data.get("max_dimension", 1600),
                    stat.st_mtime_ns,
                    stat.st_ctime_ns,
                    stat.st_size,
                    *(
                        (str(data.get("fits_stretch") or "auto"),)
                        if is_fits_input(str(data.get("image_path", "")))
                        else ()
                    ),
                )
            except OSError:
                cache_key = None
            with self.condition:
                message = self.cache.get(cache_key) if cache_key is not None else None
                if message is not None:
                    self.cache.move_to_end(cache_key)
            if message is None:
                message = render_result_preview(data)
                if isinstance(message, PreviewReady) and cache_key is not None:
                    with self.condition:
                        self._keep(cache_key, message)
            # Every answer, a cache hit and a failure from the large-result
            # child or its timeout included, names the request it answers.
            if isinstance(message, (PreviewReady, PreviewFailed)):
                message = replace(
                    message,
                    slot=str(data.get("slot", "")),
                    generation=_generation(data),
                    target_id=str(data.get("target_id", "")),
                )
            with self.condition:
                if self.closed:
                    return
            self.emit(message)
