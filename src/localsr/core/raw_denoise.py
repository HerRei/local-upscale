"""RAW denoise (Labs): clean the sensor data of a camera RAW file before it is developed.

The step replaces `rawpy.postprocess` for its photo (`_develop_raw` in `core/image_io.py`) and
hands the pipeline what that returns, a 16-bit or 8-bit sRGB picture of the same size and
orientation, so everything after it (Low light, JPEG, Blur, Colour, the upscale) is unchanged.
Design, measurements and fallbacks: `docs/design/raw-denoise.md`.

The networks are RawForge's TreeNet denoisers on ONNX Runtime (CPU; MIT, see
`docs/model-licenses.md`): TreeNet (ShadowWeightedL1) for Bayer files at Quick and Best, and a
separate model for Fujifilm X-Trans files. They are driven here from their published input description, with our own
code for everything around them:

* Bayer files: the mosaic is normalised per photosite (black and white level), its 2x2 blocks
  are mapped to linear Rec.2020 without white balance, demosaiced with the Malvar-He-Cutler
  filters, clipped to [0, 1] and denoised in 256 px windows. `ISO / 6400` conditions the network.
* X-Trans files: LibRaw demosaics, the camera RGB goes to the X-Trans network (static 256 px
  windows, no conditioning).
* The result goes back to linear camera RGB and is developed by `develop_linear` (camera white
  balance, camera to sRGB, LibRaw's brightness rule, the BT.709 curve), which matches
  `rawpy.postprocess` within one level of 255.

A file the step cannot handle raises `Unavailable` with a sentence for the user, and the caller
develops it the ordinary way.
"""

from __future__ import annotations

import functools
import importlib.util
import os
import platform
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import raw_develop
from .model_catalog import CATALOG_BY_ID, verify_file_checksum

FEATURE = "image_raw_denoise"
STEP_ID = "raw_denoise"
# The catalog ids: the Bayer network (Quick and Best) and the one for X-Trans files.
BAYER_MODEL = "rawdenoise_treenet"
XTRANS_MODEL = "rawdenoise_treenet_xtrans"
BAYER_MODELS = (BAYER_MODEL,)
# A photo without a readable ISO is denoised as if it had this one. Measured: moving the ISO
# fed to the network 160-fold changed the result by 4 to 12 %, so the middle is a safe default.
MIDDLE_ISO = 3200
MAX_ISO = 65535
# The most megapixels the step runs on (the buffers are 30 bytes per pixel beyond the model).
MAX_PIXELS = 60_000_000
# The network's window and the context discarded on each side of it.
WINDOW = 256
HALO = 32
MODEL_THREADS = 8
# Median seconds per 256 px CPU window from three interleaved Apple M1 Pro runs.
# Used until the running job has timed enough of its own windows.
SECONDS_PER_WINDOW = {BAYER_MODEL: 0.145, XTRANS_MODEL: 0.150}
# Rows of the mosaic demosaiced at a time.
_BAND = 512

# LibRaw-independent constant: XYZ (D65) to linear Rec.2020, the space the Bayer networks use.
_XYZ_TO_REC2020 = np.array(
    [
        [1.7166511880, -0.3556707838, -0.2533662814],
        [-0.6666843518, 1.6164812366, 0.0157685458],
        [0.0176398574, -0.0427706133, 0.9421031212],
    ],
    dtype=np.float64,
)


class Unavailable(Exception):
    """The photo is developed the ordinary way; the message says why, in plain words."""


@dataclass(frozen=True)
class RawDenoiseRequest:
    """What the job gives the loader: the model, the photo's ISO and the job's callbacks."""

    model_id: str
    model_path: str
    iso: int | None = None
    # `progress(done, total)` after every window; `should_stop()` before every window.
    progress: Callable[[int, int], None] | None = None
    should_stop: Callable[[], bool] | None = None


def has_onnxruntime() -> bool:
    return importlib.util.find_spec("onnxruntime") is not None


# ---------------------------------------------------------------------------------------------
# Malvar-He-Cutler demosaic (2004), written from the published filter coefficients.
# ---------------------------------------------------------------------------------------------

# Each kernel is (dy, dx, weight / 8) taps around the pixel it fills in.
_G_AT_RB = (
    (-2, 0, -1.0),
    (-1, 0, 2.0),
    (0, -2, -1.0),
    (0, -1, 2.0),
    (0, 0, 4.0),
    (0, 1, 2.0),
    (0, 2, -1.0),
    (1, 0, 2.0),
    (2, 0, -1.0),
)
# R at a green site in a red row, and B at a green site in a blue row: red or blue to the sides.
_RB_AT_G_SIDES = (
    (-2, 0, 0.5),
    (-1, -1, -1.0),
    (-1, 1, -1.0),
    (0, -2, -1.0),
    (0, -1, 4.0),
    (0, 0, 5.0),
    (0, 1, 4.0),
    (0, 2, -1.0),
    (1, -1, -1.0),
    (1, 1, -1.0),
    (2, 0, 0.5),
)
# R at a green site in a blue row, and B at a green site in a red row: above and below.
_RB_AT_G_ABOVE = tuple((dx, dy, weight) for dy, dx, weight in _RB_AT_G_SIDES)
# R at a blue site, B at a red site.
_RB_AT_BR = (
    (-2, 0, -1.5),
    (-1, -1, 2.0),
    (-1, 1, 2.0),
    (0, -2, -1.5),
    (0, 0, 6.0),
    (0, 2, -1.5),
    (1, -1, 2.0),
    (1, 1, 2.0),
    (2, 0, -1.5),
)


def _phase(padded: np.ndarray, py: int, px: int, taps, rows: int, cols: int) -> np.ndarray:
    """The filter ``taps`` evaluated at every photosite of one CFA phase.

    ``padded`` has two rows and columns of reflected border on every side; the phase's sites
    are ``py + 2i`` and ``px + 2j`` of the band.
    """
    total = np.zeros((rows, cols), dtype=np.float32)
    for dy, dx, weight in taps:
        view = padded[py + 2 + dy :: 2, px + 2 + dx :: 2][:rows, :cols]
        total += np.float32(weight / 8.0) * view
    return total


@functools.cache
def _malvar_kernels() -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    def build(taps) -> np.ndarray:
        kernel = np.zeros((5, 5), dtype=np.float32)
        for dy, dx, weight in taps:
            kernel[2 + dy, 2 + dx] = weight / 8.0
        return kernel

    return (
        build(_G_AT_RB),
        build(_RB_AT_G_SIDES),
        build(_RB_AT_G_ABOVE),
        build(_RB_AT_BR),
    )


def demosaic_malvar(mosaic: np.ndarray) -> np.ndarray:
    """Demosaic an RGGB mosaic (float32, even height and width) to (H, W, 3).

    Rows are done in bands of 512 with two reflected rows of context, so the peak memory is the
    result plus a band. The border is reflected about the edge photosite, which keeps the colour
    of every mirrored photosite right.
    """
    height, width = mosaic.shape
    if height % 2 or width % 2:
        raise ValueError("The mosaic must have an even height and width.")
    try:
        import cv2
    except ImportError:
        cv2 = None

    result = np.empty((height, width, 3), dtype=np.float32)
    half_cols = width // 2
    kernels = _malvar_kernels() if cv2 is not None else None
    for top in range(0, height, _BAND):
        bottom = min(top + _BAND, height)
        bh = bottom - top
        band = mosaic[max(top - 2, 0) : min(bottom + 2, height)]
        padded = np.ascontiguousarray(
            np.pad(
                band,
                (
                    (2 if top == 0 else 0, 2 if bottom == height else 0),
                    (2, 2),
                ),
                mode="reflect",
            ),
            dtype=np.float32,
        )
        out = result[top:bottom]
        if cv2 is not None and kernels is not None:
            k_g_rb, k_rb_s, k_rb_a, k_rb_br = kernels
            g_rb = cv2.filter2D(padded, cv2.CV_32F, k_g_rb, borderType=cv2.BORDER_CONSTANT)[
                2 : 2 + bh, 2 : 2 + width
            ]
            rb_s = cv2.filter2D(padded, cv2.CV_32F, k_rb_s, borderType=cv2.BORDER_CONSTANT)[
                2 : 2 + bh, 2 : 2 + width
            ]
            rb_a = cv2.filter2D(padded, cv2.CV_32F, k_rb_a, borderType=cv2.BORDER_CONSTANT)[
                2 : 2 + bh, 2 : 2 + width
            ]
            rb_br = cv2.filter2D(padded, cv2.CV_32F, k_rb_br, borderType=cv2.BORDER_CONSTANT)[
                2 : 2 + bh, 2 : 2 + width
            ]
            centre = padded[2 : 2 + bh, 2 : 2 + width]
            out[0::2, 0::2, 0] = centre[0::2, 0::2]
            out[0::2, 0::2, 1] = g_rb[0::2, 0::2]
            out[0::2, 0::2, 2] = rb_br[0::2, 0::2]
            out[0::2, 1::2, 0] = rb_s[0::2, 1::2]
            out[0::2, 1::2, 1] = centre[0::2, 1::2]
            out[0::2, 1::2, 2] = rb_a[0::2, 1::2]
            out[1::2, 0::2, 0] = rb_a[1::2, 0::2]
            out[1::2, 0::2, 1] = centre[1::2, 0::2]
            out[1::2, 0::2, 2] = rb_s[1::2, 0::2]
            out[1::2, 1::2, 0] = rb_br[1::2, 1::2]
            out[1::2, 1::2, 1] = g_rb[1::2, 1::2]
            out[1::2, 1::2, 2] = centre[1::2, 1::2]
            continue
        rows = bh // 2
        # Photosite phases of an RGGB block: R (0, 0), G1 (0, 1), G2 (1, 0), B (1, 1).
        out[0::2, 0::2, 0] = padded[2::2, 2::2][:rows, :half_cols]
        out[0::2, 0::2, 1] = _phase(padded, 0, 0, _G_AT_RB, rows, half_cols)
        out[0::2, 0::2, 2] = _phase(padded, 0, 0, _RB_AT_BR, rows, half_cols)
        out[0::2, 1::2, 0] = _phase(padded, 0, 1, _RB_AT_G_SIDES, rows, half_cols)
        out[0::2, 1::2, 1] = padded[2::2, 3::2][:rows, :half_cols]
        out[0::2, 1::2, 2] = _phase(padded, 0, 1, _RB_AT_G_ABOVE, rows, half_cols)
        out[1::2, 0::2, 0] = _phase(padded, 1, 0, _RB_AT_G_ABOVE, rows, half_cols)
        out[1::2, 0::2, 1] = padded[3::2, 2::2][:rows, :half_cols]
        out[1::2, 0::2, 2] = _phase(padded, 1, 0, _RB_AT_G_SIDES, rows, half_cols)
        out[1::2, 1::2, 0] = _phase(padded, 1, 1, _RB_AT_BR, rows, half_cols)
        out[1::2, 1::2, 1] = _phase(padded, 1, 1, _G_AT_RB, rows, half_cols)
        out[1::2, 1::2, 2] = padded[3::2, 3::2][:rows, :half_cols]
    return result


# ---------------------------------------------------------------------------------------------
# Input and output of the Bayer networks.
# ---------------------------------------------------------------------------------------------


def rec2020_from_camera(xyz_to_camera: np.ndarray) -> np.ndarray:
    """The 3x3 matrix from camera RGB to linear Rec.2020 (no white balance)."""
    return _XYZ_TO_REC2020 @ np.linalg.inv(np.asarray(xyz_to_camera, dtype=np.float64))


def _quad_transform(matrix: np.ndarray) -> np.ndarray:
    """The 3x3 colour matrix as a 4x4 on the planes R, G1, G2, B of an RGGB block (the green
    contribution is shared between its two samples)."""
    t = matrix
    return np.array(
        [
            [t[0, 0], t[0, 1] / 2, t[0, 1] / 2, t[0, 2]],
            [t[1, 0], t[1, 1], 0.0, t[1, 2]],
            [t[1, 0], 0.0, t[1, 1], t[1, 2]],
            [t[2, 0], t[2, 1] / 2, t[2, 1] / 2, t[2, 2]],
        ],
        dtype=np.float32,
    )


def bayer_input(data: raw_develop.RawData) -> tuple[np.ndarray, tuple[int, int]]:
    """The network's input from a Bayer file: linear Rec.2020, demosaiced, clipped to [0, 1],
    float16, shape (H', W', 3), and the (row, column) of its first pixel in the visible area.

    The mosaic is cropped by at most one row and column so it starts R G / G B, then to even size.
    """
    meta = data.meta
    if meta.xyz_to_camera is None:
        raise Unavailable("This camera's colour matrix is not known to LocalSR.")
    row, col = meta.bayer_offset
    normalised = raw_develop.normalise_mosaic(data)[row:, col:]
    height, width = normalised.shape[0] // 2 * 2, normalised.shape[1] // 2 * 2
    normalised = normalised[:height, :width]
    quad = _quad_transform(rec2020_from_camera(np.asarray(meta.xyz_to_camera)))
    planes = np.empty((4, height // 2, width // 2), dtype=np.float32)
    planes[0] = normalised[0::2, 0::2]
    planes[1] = normalised[0::2, 1::2]
    planes[2] = normalised[1::2, 0::2]
    planes[3] = normalised[1::2, 1::2]
    del normalised
    mapped = np.tensordot(quad, planes, axes=(1, 0)).astype(np.float32)
    del planes
    mosaic = raw_develop.unpack_bayer(mapped)
    del mapped
    rgb = demosaic_malvar(mosaic)
    del mosaic
    np.clip(rgb, 0.0, 1.0, out=rgb)
    return rgb.astype(np.float16), (row, col)


def camera_from_output(
    denoised: np.ndarray, xyz_to_camera: np.ndarray, size: tuple[int, int], origin: tuple[int, int]
) -> np.ndarray:
    """The network's linear Rec.2020 result as linear camera RGB (float16) of the visible
    area's own size: the pixels the mosaic crop dropped are filled with the nearest edge."""
    back = np.linalg.inv(rec2020_from_camera(xyz_to_camera)).astype(np.float32)
    rows, cols, _ = denoised.shape
    for top in range(0, rows, _BAND):
        band = denoised[top : top + _BAND].astype(np.float32)
        denoised[top : top + _BAND] = (band @ back.T).astype(np.float16)
    height, width = size
    row, col = origin
    if (rows, cols) == (height, width):
        return denoised
    padded = np.pad(
        denoised,
        ((row, height - rows - row), (col, width - cols - col), (0, 0)),
        mode="edge",
    )
    return padded


# ---------------------------------------------------------------------------------------------
# The model.
# ---------------------------------------------------------------------------------------------


def verified_model_path(model_id: str, model_path: str) -> str:
    """``model_path`` after checking it is the catalog's file for ``model_id``, intact."""
    model = CATALOG_BY_ID.get(model_id)
    if model is None or model.model_id not in (*BAYER_MODELS, XTRANS_MODEL):
        raise ValueError(f"The RAW denoise stage cannot use the model {model_id or model_path!r}.")
    if not verify_file_checksum(model_path, model.sha256, expected_size=model.size_bytes):
        raise ValueError(f"{model.display_name} failed its integrity check. Download it again.")
    return model_path


EP_ENV = "LOCALSR_RAW_DENOISE_EP"


def _onnx_providers() -> list[Any]:
    """ONNX Runtime execution providers for TreeNet, with CPU always as fallback.

    Controlled by ``LOCALSR_RAW_DENOISE_EP`` (``auto``/unset, ``cpu``, ``coreml``, ``cuda``,
    ``rocm``). On Apple Silicon arm64, ``auto`` prefers ``CoreMLExecutionProvider`` (MLProgram
    targeting ANE/GPU, ~27x faster than CPU on TreeNet-shaped FP16 CNNs) with automatic
    fallback to ``CPUExecutionProvider`` if session creation or inference fails.
    """
    mode = os.environ.get(EP_ENV, "auto").strip().lower() or "auto"
    if mode == "cpu":
        return ["CPUExecutionProvider"]
    try:
        import onnxruntime as ort

        available = set(ort.get_available_providers())
    except Exception:  # noqa: BLE001
        return ["CPUExecutionProvider"]

    from .edition import is_legacy_apple_silicon_macos

    if (
        mode in {"auto", "coreml"}
        and sys.platform == "darwin"
        and platform.machine() == "arm64"
        and not is_legacy_apple_silicon_macos()
    ):
        if "CoreMLExecutionProvider" in available:
            return [
                (
                    "CoreMLExecutionProvider",
                    {"ModelFormat": "MLProgram", "MLComputeUnits": "ALL"},
                ),
                "CPUExecutionProvider",
            ]
    if mode in {"auto", "cuda"} and "CUDAExecutionProvider" in available:
        return ["CUDAExecutionProvider", "CPUExecutionProvider"]
    if mode in {"auto", "rocm"} and "ROCMExecutionProvider" in available:
        return ["ROCMExecutionProvider", "CPUExecutionProvider"]
    return ["CPUExecutionProvider"]


class _Network:
    """One TreeNet ONNX graph: float16 windows in, float16 windows out."""

    def __init__(self, path: str, iso: int | None, conditioned: bool) -> None:
        self._path = os.fspath(path)
        self._using_cpu = False
        providers = _onnx_providers()
        self._open_session(providers)
        value = min(int(iso or MIDDLE_ISO), MAX_ISO) / 6400.0 if conditioned else 0.0
        self.cond = np.array([[value]], dtype=np.float16)

    def _open_session(self, providers: list[Any]) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, min(MODEL_THREADS, os.cpu_count() or 1))
        options.log_severity_level = 3
        self._using_cpu = providers == ["CPUExecutionProvider"]
        try:
            self.session = ort.InferenceSession(
                self._path, sess_options=options, providers=providers
            )
            self.names = {item.name for item in self.session.get_inputs()}
        except InterruptedError:
            raise
        except Exception as error:
            if not self._using_cpu:
                self._open_session(["CPUExecutionProvider"])
                return
            raise Unavailable(f"TreeNet could not open its model: {error}") from error

    def __call__(self, window: np.ndarray) -> np.ndarray:
        batch = np.ascontiguousarray(window.transpose(2, 0, 1)[None], dtype=np.float16)
        feed = {"input": batch, "cond": self.cond}
        filtered = {name: value for name, value in feed.items() if name in self.names}
        try:
            (result,) = self.session.run(["output"], filtered)
            arr = np.asarray(result)
            if not self._using_cpu and not np.isfinite(arr).all():
                raise ValueError("Accelerator EP returned non-finite pixels.")
        except InterruptedError:
            raise
        except Exception as error:
            if not self._using_cpu:
                self._open_session(["CPUExecutionProvider"])
                try:
                    (result,) = self.session.run(["output"], filtered)
                    arr = np.asarray(result)
                except InterruptedError:
                    raise
                except Exception as cpu_error:
                    raise Unavailable(f"TreeNet could not denoise a window: {cpu_error}") from (
                        cpu_error
                    )
            else:
                raise Unavailable(f"TreeNet could not denoise a window: {error}") from error
        return np.ascontiguousarray(arr[0].transpose(1, 2, 0))


def _windows(request: RawDenoiseRequest, network: _Network, picture: np.ndarray) -> np.ndarray:
    return raw_develop.apply_in_windows(
        picture,
        network,
        window=WINDOW,
        halo=HALO,
        out_dtype=np.float16,
        progress=request.progress,
        should_stop=request.should_stop,
    )


def window_count(height: int, width: int) -> int:
    core = WINDOW - 2 * HALO
    return -(-height // core) * -(-width // core)


def xtrans_model_path(request: RawDenoiseRequest) -> str:
    """The X-Trans network beside the chosen model (the catalog stores them in one folder)."""
    model = CATALOG_BY_ID[XTRANS_MODEL]
    if request.model_id == XTRANS_MODEL:
        return verified_model_path(XTRANS_MODEL, request.model_path)
    candidate = Path(request.model_path).parent / model.filename
    if not candidate.is_file():
        raise Unavailable(
            f"{model.display_name} is not installed, and this camera's RAW files need it. "
            "Download it in the Model Library."
        )
    return verified_model_path(XTRANS_MODEL, os.fspath(candidate))


def develop(
    path: str,
    request: RawDenoiseRequest,
    *,
    output_bps: int = 8,
    source_bytes: bytes | None = None,
) -> np.ndarray:
    """The photo at ``path`` denoised in the RAW domain and developed to sRGB.

    uint8 or uint16, (height, width, 3), rotated to the camera's orientation: the picture
    `_develop_raw` would return for the same file and bit depth. ``source_bytes`` are the
    file's bytes when the caller has already checked them against the file, as for
    `_develop_raw`. Raises `Unavailable` for a photo the step cannot run on;
    `InterruptedError` when the job is stopped.
    """
    if not has_onnxruntime():
        raise Unavailable("ONNX Runtime is missing from this LocalSR.")
    try:
        data = raw_develop.read_raw(path, source_bytes=source_bytes)
    except (ValueError, RuntimeError) as error:
        raise Unavailable(str(error)) from error
    meta = data.meta
    if meta.width * meta.height > MAX_PIXELS:
        raise Unavailable(
            f"This photo has more than {MAX_PIXELS // 1_000_000} megapixels, which RAW denoise "
            "does not take."
        )
    if meta.cfa == "bayer":
        if request.model_id not in BAYER_MODELS:
            raise Unavailable("This model is for Fujifilm X-Trans RAW files.")
        model_path = verified_model_path(request.model_id, request.model_path)
        network = _Network(model_path, request.iso, conditioned=True)
        try:
            picture, origin = bayer_input(data)
        except (ValueError, RuntimeError) as error:
            raise Unavailable(str(error)) from error
        del data
        result = _windows(request, network, picture)
        del picture
        assert meta.xyz_to_camera is not None
        linear = camera_from_output(
            result, np.asarray(meta.xyz_to_camera), (meta.height, meta.width), origin
        )
    elif meta.cfa == "xtrans":
        del data
        model_path = xtrans_model_path(request)
        network = _Network(model_path, request.iso, conditioned=False)
        try:
            camera, meta = raw_develop.linear_camera_rgb(path, source_bytes=source_bytes)
        except (ValueError, RuntimeError) as error:
            raise Unavailable(str(error)) from error
        np.clip(camera, 0.0, 1.0, out=camera)
        picture = camera.astype(np.float16)
        del camera
        linear = _windows(request, network, picture)
        del picture
    else:
        raise Unavailable("This camera's sensor layout is not supported by RAW denoise.")
    return raw_develop.develop_linear(linear, meta, output_bps=output_bps)
