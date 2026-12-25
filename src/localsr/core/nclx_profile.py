"""ICC profiles for pictures that name their colours by code point (an AVIF ``colr nclx`` box).

An AVIF may carry no ICC profile and name its primaries and transfer by the ITU-T H.273
code points instead. Pillow reads only an embedded ICC, so such a Display P3 file was read
as sRGB. :func:`nclx_profile` builds the matching matrix/curve ICC profile, which the load
paths then treat like an embedded one: the 8-bit path converts it to sRGB, the 16-bit path
keeps it.

H.273 code points used here (ColourPrimaries, TransferCharacteristics):

* primaries 9 = ITU-R BT.2020, 12 = SMPTE EG 432-1 (P3 with a D65 white, "Display P3").
  11 is DCI-P3 with the DCI white and 13 to 21 are reserved; they are left alone.
* transfer 13 = IEC 61966-2-1 (the sRGB curve); 1, 6, 14 and 15 = the BT.709 curve
  (BT.601 and BT.2020 use the same one). 2 is "unspecified", read as the sRGB curve as
  viewers do for still pictures. PQ (16), HLG (18) and the rest are left alone.
"""

from __future__ import annotations

import struct
from functools import lru_cache

import numpy as np

_PRIMARIES = {
    # (red, green, blue) chromaticities, all with the D65 white point.
    9: ("BT.2020", ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))),
    12: ("Display P3", ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))),
}
_D65 = (0.3127, 0.3290)
_D50 = np.array([0.9642, 1.0, 0.8249])
# ICC parametric curve type 3, (g, a, b, c, d): Y = (aX + b)^g for X >= d, Y = cX below.
_SRGB_CURVE = (2.4, 1 / 1.055, 0.055 / 1.055, 1 / 12.92, 0.04045)
_BT709_CURVE = (1 / 0.45, 1 / 1.099, 0.099 / 1.099, 1 / 4.5, 0.081)
_CURVES = {13: _SRGB_CURVE, 2: _SRGB_CURVE, 1: _BT709_CURVE, 6: _BT709_CURVE}
_CURVES.update({14: _BT709_CURVE, 15: _BT709_CURVE})
_BRADFORD = np.array(
    [[0.8951, 0.2664, -0.1614], [-0.7502, 1.7135, 0.0367], [0.0389, -0.0685, 1.0296]]
)


def nclx_profile(primaries: int, transfer: int) -> bytes | None:
    """The ICC profile for H.273 ``primaries`` and ``transfer``; ``None`` when the pair is
    sRGB-like (BT.709 primaries), HDR or not one LocalSR maps (the picture then stays as
    it is read)."""
    if primaries not in _PRIMARIES or transfer not in _CURVES:
        return None
    return _build(primaries, transfer)


def avif_nclx(head: bytes) -> tuple[int, int] | None:
    """The (primaries, transfer) of the first ``colr nclx`` box in an AVIF's leading bytes."""
    at = head.find(b"colrnclx")
    if at < 4 or len(head) < at + 15:
        return None
    primaries, transfer = struct.unpack(">HH", head[at + 8 : at + 12])
    return primaries, transfer


def _xyz(xy: tuple[float, float]) -> np.ndarray:
    x, y = xy
    return np.array([x / y, 1.0, (1.0 - x - y) / y])


@lru_cache(maxsize=8)
def _build(primaries: int, transfer: int) -> bytes:
    name, colours = _PRIMARIES[primaries]
    if _CURVES[transfer] is _BT709_CURVE:
        name += " (BT.709 curve)"
    elif primaries != 12:
        name += " (sRGB curve)"
    white = _xyz(_D65)
    columns = np.stack([_xyz(xy) for xy in colours], axis=1)
    to_xyz = columns * np.linalg.solve(columns, white)
    # Bradford adaptation from D65 to the D50 connection space, as ICC v4 asks.
    cone = _BRADFORD @ white, _BRADFORD @ _D50
    chad = np.linalg.inv(_BRADFORD) @ np.diag(cone[1] / cone[0]) @ _BRADFORD
    colorants = chad @ to_xyz

    def s15(values) -> bytes:
        return b"".join(struct.pack(">i", round(float(v) * 65536)) for v in values)

    def mluc(text: str) -> bytes:
        encoded = text.encode("utf-16-be")
        return (
            b"mluc\0\0\0\0"
            + struct.pack(">II2s2sII", 1, 12, b"en", b"US", len(encoded), 28)
            + encoded
        )

    curve = b"para\0\0\0\0" + struct.pack(">HH", 3, 0) + s15(_CURVES[transfer])
    tags = [
        (b"desc", mluc(name)),
        (b"cprt", mluc("No copyright, use freely")),
        (b"wtpt", b"XYZ \0\0\0\0" + s15(_D50)),
        (b"chad", b"sf32\0\0\0\0" + s15(chad.ravel())),
        (b"rXYZ", b"XYZ \0\0\0\0" + s15(colorants[:, 0])),
        (b"gXYZ", b"XYZ \0\0\0\0" + s15(colorants[:, 1])),
        (b"bXYZ", b"XYZ \0\0\0\0" + s15(colorants[:, 2])),
        (b"rTRC", curve),
        (b"gTRC", curve),
        (b"bTRC", curve),
    ]
    table = struct.pack(">I", len(tags))
    body = b""
    offset = 128 + 4 + 12 * len(tags)
    placed: dict[bytes, int] = {}
    for signature, data in tags:
        if data not in placed:
            placed[data] = offset + len(body)
            body += data + b"\0" * (-len(data) % 4)
        table += signature + struct.pack(">II", placed[data], len(data))
    size = offset + len(body)
    header = (
        struct.pack(">I4sI4s4s4s", size, b"\0" * 4, 0x04300000, b"mntr", b"RGB ", b"XYZ ")
        + struct.pack(">6H", 2026, 1, 1, 0, 0, 0)
        + b"acsp"
        + b"\0" * 24
        + struct.pack(">I", 0)
        + s15(_D50)
        + b"\0" * 48
    )
    assert len(header) == 128
    return header + table + body
