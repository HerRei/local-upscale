"""SDR to HDR conversion: inverse tone mapping after Report ITU-R BT.2446-1, Method C.

The steps follow the ITU texts:

1. BT.1886 reference EOTF (with a zero black level, the approximation Report ITU-R
   BT.2408-9 § 5.1.1 uses) turns the SDR R'G'B' into display light, 100 cd/m2 at 100% SDR.
2. Recommendation ITU-R BT.2087-0 (M2) converts BT.709 primaries to BT.2020 in linear
   light.
3. Report ITU-R BT.2446-1 § 6.2 inverts the Method C tone mapping of § 6.1: the crosstalk
   matrix (eq. 2), Yxy through the BT.2020 XYZ matrix (eqs. 3, 4), the inverse of the
   linear-plus-log curve (eq. 5) on Y alone, back to RGB (eqs. 11-13) and the inverse
   crosstalk matrix (eq. 14). At strength 0 the curve is the Report's own (eq. 10: 96% SDR
   at HDR Reference White, 75% HLG). ``strength`` replaces that condition of eq. (9) by
   "100% SDR lands on a higher peak", as § 6.1.4 allows for other production intents, and
   derives k2..k4 from eqs. (6)-(9): 1 puts 100% SDR at the 1 000 cd/m2 reference peak of
   BT.2408-9 § 6.2. k1 (skin tones, 70% SDR to 50% HLG) and the 80% SDR knee stay, so
   shadows, mid-tones and skin keep their level at every strength.
4. Recommendation ITU-R BT.2100-3 encodes the display light: the PQ inverse EOTF
   (Table 4), or for HLG the inverse OOTF (Note 5i, nominal peak 1 000 cd/m2, system
   gamma 1.2, black at 0 as BT.2408-9 § 6.2 asks for conversions) followed by the HLG OETF
   (Table 5).

Everything is per pixel and fixed, so a video stays temporally stable (BT.2446-1 § 2.1,
requirement 5). The arithmetic runs in torch, on the job's device.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import torch
import torch.nn.functional as F

# BT.2100-3 Table 5: HLG OETF constants (b and c as in Note 5c).
HLG_A = 0.17883277
HLG_B = 1 - 4 * HLG_A
HLG_C = 0.5 - HLG_A * math.log(4 * HLG_A)
# BT.2100-3 Table 4: PQ constants.
PQ_M1 = 2610 / 16384
PQ_M2 = 2523 / 4096 * 128
PQ_C1 = 3424 / 4096
PQ_C2 = 2413 / 4096 * 32
PQ_C3 = 2392 / 4096 * 32

# Nominal peak of the HLG reference display and the PQ/HLG bridge point (BT.2408-9 § 6.2).
REFERENCE_PEAK = 1000.0
# SDR display white of the BT.1886 reference EOTF that BT.2446-1 assumes (100 cd/m2).
SDR_WHITE = 100.0
# BT.2020 luminance coefficients (BT.2100-3 Table 5, Ys).
BT2020_LUMINANCE = (0.2627, 0.6780, 0.0593)


def _xyz_from_primaries(primaries, white) -> np.ndarray:
    """The RGB to XYZ matrix of a colour space from its xy primaries and white point."""
    base = np.array([[x / y, 1.0, (1 - x - y) / y] for x, y in primaries], dtype=np.float64).T
    wx, wy = white
    return base * np.linalg.solve(base, np.array([wx / wy, 1.0, (1 - wx - wy) / wy]))


_D65 = (0.3127, 0.3290)
# BT.709-6 and BT.2020-2 primaries (R, G, B).
_BT709_PRIMARIES = ((0.640, 0.330), (0.300, 0.600), (0.150, 0.060))
_BT2020_PRIMARIES = ((0.708, 0.292), (0.170, 0.797), (0.131, 0.046))
# BT.2087-0 M2: linear BT.709 RGB to linear BT.2020 RGB. Its NOTE 3 says the printed values
# were computed in high precision and rounded to four decimals; this is that matrix.
BT709_TO_BT2020 = np.linalg.solve(
    _xyz_from_primaries(_BT2020_PRIMARIES, _D65), _xyz_from_primaries(_BT709_PRIMARIES, _D65)
)

# BT.2446-1 eq. (3) and eq. (13), as printed: linear BT.2020 RGB to XYZ and back.
METHOD_C_RGB_TO_XYZ = np.array(
    [[0.6370, 0.1446, 0.1689], [0.2627, 0.6780, 0.0593], [0.0000, 0.0281, 1.0610]],
    dtype=np.float64,
)
METHOD_C_XYZ_TO_RGB = np.array(
    [[1.7167, -0.3557, -0.2534], [-0.6667, 1.6165, 0.0158], [0.0176, -0.0428, 0.9421]],
    dtype=np.float64,
)


def pq_inverse_eotf(nits: torch.Tensor, *, inplace: bool = False) -> torch.Tensor:
    """BT.2100-3 Table 4, EOTF^-1: display light in cd/m2 to the PQ signal E' in [0, 1]."""
    power = nits.div_(10000.0) if inplace else nits.div(10000.0)
    power.clamp_(0.0, 1.0).pow_(PQ_M1)
    denom = power.mul(PQ_C3).add_(1.0)
    power.mul_(PQ_C2).add_(PQ_C1).div_(denom).pow_(PQ_M2)
    del denom
    return power


def hlg_oetf(scene: torch.Tensor, *, inplace: bool = False) -> torch.Tensor:
    """BT.2100-3 Table 5, HLG OETF: normalised scene light E in [0, 1] to E'."""
    e = scene.clamp_(0.0, 1.0) if inplace else scene.clamp(0.0, 1.0)
    high = e.mul(12.0).sub_(HLG_B).clamp_min_(1e-12).log_().mul_(HLG_A).add_(HLG_C)
    low_mask = e <= 1 / 12
    low = e.mul_(3.0).sqrt_() if inplace else e.mul(3.0).sqrt_()
    return torch.where(low_mask, low, high)


def hlg_inverse_oetf(signal: float) -> float:
    """BT.2100-3 Table 5, OETF^-1, for one signal level."""
    if signal <= 0.5:
        return signal * signal / 3
    return (math.exp((signal - HLG_C) / HLG_A) + HLG_B) / 12


def bt2020_luminance(light: torch.Tensor, weights: torch.Tensor | None = None) -> torch.Tensor:
    """BT.2020 luminance of RGB light (last axis), as a weighted sum of the three channels.

    Not ``light @ weights``: a product with a vector is a matrix-vector product, which ROCm
    runs in rocBLAS gemv, and the ROCm wheel's rocBLAS has no gfx906 code for it, so on a
    Radeon VII it ends the engine (SIGSEGV). Elementwise ops run on every GPU.
    """
    if weights is None:
        weights = torch.tensor(BT2020_LUMINANCE, dtype=light.dtype, device=light.device)
    luminance = light[..., 0] * weights[0]
    luminance.addcmul_(light[..., 1], weights[1])
    return luminance.addcmul_(light[..., 2], weights[2])


def hlg_inverse_eotf(
    display: torch.Tensor,
    peak: float = REFERENCE_PEAK,
    *,
    inplace: bool = False,
    weights: torch.Tensor | None = None,
) -> torch.Tensor:
    """Display light RGB in cd/m2 (last axis) to the HLG signal for a ``peak`` display.

    BT.2100-3 Note 5i inverts the OOTF with alpha = ``peak`` and the black level at 0; the
    HLG OETF then gives E'. The system gamma follows Note 5f (1.2 at 1 000 cd/m2).
    """
    gamma = 1.2 + 0.42 * math.log10(peak / 1000.0)
    light = display.clamp_min_(0.0) if inplace else display.clamp_min(0.0)
    luminance = bt2020_luminance(light, weights)
    # Rs = (Yd / alpha)^((1 - gamma) / gamma) * Rd / alpha; a black pixel stays black.
    scale = luminance.clamp_min(1e-30).div_(peak).pow_((1 - gamma) / gamma).div_(peak)
    scale = torch.where(luminance > 0, scale, 0.0)
    del luminance
    light.mul_(scale[..., None])
    del scale
    return hlg_oetf(light, inplace=True)


@dataclass(frozen=True)
class MethodCCurve:
    """The tone curve of BT.2446-1 § 6.1.4 (eq. 5); luminances in cd/m2."""

    k1: float
    k2: float
    k3: float
    k4: float

    @property
    def inflection(self) -> float:
        """Y_HDR,ip of eq. (6): the HDR luminance of the 80% SDR knee."""
        return 58.5 / self.k1

    def tone_map(self, y_hdr: float) -> float:
        """Eq. (5): HDR luminance to SDR luminance."""
        if y_hdr < self.inflection:
            return self.k1 * y_hdr
        return self.k2 * math.log(y_hdr / self.inflection - self.k3) + self.k4

    def inverse(self, y_sdr: torch.Tensor) -> torch.Tensor:
        """The inverse of eq. (5) (§ 6.2): SDR luminance to HDR luminance."""
        expanded = y_sdr.sub(self.k4).div_(self.k2).exp_().add_(self.k3).mul_(self.inflection)
        return torch.where(y_sdr < self.k1 * self.inflection, y_sdr / self.k1, expanded)


# BT.2446-1 eq. (10), as printed.
REPORT_CURVE = MethodCCurve(k1=0.83802, k2=15.09968, k3=0.74204, k4=78.99439)


def method_c_curve(y_hdr_reference: float, y_sdr_reference: float) -> MethodCCurve:
    """k1..k4 from BT.2446-1 eqs. (6)-(9) for one condition on the highlight part.

    k1 is the skin tone gain (70% SDR on a 100 cd/m2 BT.1886 display against 50% HLG on a
    1 000 cd/m2 display), the knee is 80% SDR (58.5 cd/m2), and k3 is solved so that
    ``y_hdr_reference`` maps to ``y_sdr_reference``. The Report's condition is HDR
    Reference White (75% HLG) at 96% SDR.
    """
    skin_hdr = REFERENCE_PEAK * hlg_inverse_oetf(0.5) ** 1.2
    k1 = SDR_WHITE * 0.7**2.4 / skin_hdr
    knee = 58.5 / k1

    def curve(k3: float) -> MethodCCurve:
        k2 = k1 * (1 - k3) * knee  # eq. (7)
        return MethodCCurve(k1, k2, k3, k1 * knee - k2 * math.log(1 - k3))  # eq. (8)

    # Eq. (9) as a residual. The SDR level the reference reaches falls as k3 grows.
    low, high = 0.0, 1.0 - 1e-12
    if not curve(low).tone_map(y_hdr_reference) > y_sdr_reference:
        raise ValueError("No Method C curve meets this condition.")
    for _ in range(200):
        middle = (low + high) / 2
        if curve(middle).tone_map(y_hdr_reference) > y_sdr_reference:
            low = middle
        else:
            high = middle
    return curve((low + high) / 2)


def sdr_white_target(strength: float) -> float:
    """Where 100% SDR lands, in cd/m2: the Report's curve at 0, the reference peak at 1."""
    start = float(REPORT_CURVE.inverse(torch.tensor(SDR_WHITE, dtype=torch.float64)))
    s = min(1.0, max(0.0, float(strength)))
    return start * (REFERENCE_PEAK / start) ** s


def curve_for_strength(strength: float) -> MethodCCurve:
    if strength <= 0:
        return REPORT_CURVE
    return method_c_curve(sdr_white_target(strength), SDR_WHITE)


@dataclass
class ContentLight:
    """MaxCLL and MaxFALL (CTA-861.3) of the frames converted so far, in cd/m2."""

    max_cll: float = 0.0
    max_fall: float = 0.0

    def add(self, brightest: torch.Tensor) -> None:
        """``brightest`` holds each pixel's largest channel, in cd/m2."""
        self.max_cll = max(self.max_cll, float(brightest.max()))
        # float32 is the widest type every device has (MPS has no float64).
        self.max_fall = max(self.max_fall, float(brightest.float().mean()))


# The mastering display declared for PQ output: P3 primaries with a D65 white (the gamut
# most HDR10 content declares; it holds the BT.709 colours this conversion makes) at the
# 1 000 cd/m2 reference peak the conversion is made for. Black is the smallest level
# SMPTE ST 2086 can express, 0.0001 cd/m2. (R, G, B, white), CIE 1931 xy.
MASTERING_PRIMARIES = ((0.680, 0.320), (0.265, 0.690), (0.150, 0.060))
MASTERING_WHITE = _D65
MASTERING_MIN_LUMINANCE = 0.0001


def _plain_decimal(value: float, places: int) -> str:
    text = f"{value:.{places}f}".rstrip("0").rstrip(".")
    return "0" if text in {"", "-0"} else text


@dataclass
class HdrMetadata:
    """HDR10 static metadata: the mastering display (SMPTE ST 2086) and, once the frames are
    known, MaxCLL and MaxFALL (CTA-861.3). An encoder that starts before the last frame
    writes the mastering display only; 0 (not written) is CTA-861.3's "unknown"."""

    content_light: ContentLight
    max_luminance: float = REFERENCE_PEAK
    min_luminance: float = MASTERING_MIN_LUMINANCE
    primaries: tuple[tuple[float, float], tuple[float, float], tuple[float, float]] = (
        MASTERING_PRIMARIES
    )
    white_point: tuple[float, float] = MASTERING_WHITE
    has_mastering_display: bool = True
    light_known_upfront: bool = False

    def light_levels(self) -> tuple[int, int] | None:
        """(MaxCLL, MaxFALL) in whole cd/m2, or None while nothing was measured."""
        cll = min(65535, math.ceil(self.content_light.max_cll))
        fall = min(cll, math.ceil(self.content_light.max_fall))
        return (cll, fall) if cll > 0 else None

    def _display(self) -> tuple[tuple[float, float], ...]:
        red, green, blue = self.primaries
        return green, blue, red, self.white_point

    def svtav1_params(self) -> str:
        """SVT-AV1 ``mastering-display`` (chromaticities and cd/m2) and, when already known
        from the source before frame 0, ``content-light``."""
        parts: list[str] = []
        if self.has_mastering_display:
            (gx, gy), (bx, by), (rx, ry), (wx, wy) = (
                (_plain_decimal(x, 5), _plain_decimal(y, 5)) for x, y in self._display()
            )
            max_l = _plain_decimal(self.max_luminance, 4)
            min_l = _plain_decimal(self.min_luminance, 4)
            parts.append(
                f"mastering-display=G({gx},{gy})B({bx},{by})R({rx},{ry})WP({wx},{wy})"
                f"L({max_l},{min_l})"
            )
        if self.light_known_upfront and (levels := self.light_levels()) is not None:
            parts.append(f"content-light={levels[0]},{levels[1]}")
        return ":".join(parts)

    def x265_params(self) -> list[str]:
        """x265 ``master-display`` (0.00002 and 0.0001 cd/m2 units) and ``max-cll``."""
        params: list[str] = []
        if self.has_mastering_display:
            (gx, gy), (bx, by), (rx, ry), (wx, wy) = (
                (round(x / 0.00002), round(y / 0.00002)) for x, y in self._display()
            )
            params.append(
                f"master-display=G({gx},{gy})B({bx},{by})R({rx},{ry})WP({wx},{wy})"
                f"L({round(self.max_luminance / 0.0001)},{round(self.min_luminance / 0.0001)})"
            )
        if (levels := self.light_levels()) is not None:
            params.append(f"max-cll={levels[0]},{levels[1]}")
        return params

    def sei_payloads(self) -> tuple[bytes | None, bytes | None]:
        """The mastering display colour volume and content light level SEI payloads
        (big-endian, as H.265 D.2.28 and D.2.35 lay them out), for VideoToolbox."""
        mastering: bytes | None = None
        if self.has_mastering_display:
            mastering = b"".join(
                round(value / 0.00002).to_bytes(2, "big")
                for point in self._display()
                for value in point
            )
            mastering += round(self.max_luminance / 0.0001).to_bytes(4, "big")
            mastering += round(self.min_luminance / 0.0001).to_bytes(4, "big")
        levels = self.light_levels()
        light = None if levels is None else b"".join(v.to_bytes(2, "big") for v in levels)
        return mastering, light


def hdr_metadata_from_frame(frame) -> HdrMetadata | None:
    """Read SMPTE ST 2086 mastering display and CTA-861.3 MaxCLL/MaxFALL from a PyAV frame."""
    import struct

    if frame is None:
        return None
    side_data = getattr(frame, "side_data", None)
    if not side_data:
        return None

    has_md = False
    primaries = MASTERING_PRIMARIES
    white_point = MASTERING_WHITE
    max_lum = REFERENCE_PEAK
    min_lum = MASTERING_MIN_LUMINANCE
    md_entry = side_data.get("MASTERING_DISPLAY_METADATA")
    if md_entry is not None:
        raw = bytes(md_entry)
        if len(raw) >= 88:
            vals = struct.unpack("<22i", raw[:88])
            has_primaries, has_luminance = vals[20], vals[21]
            dens = vals[1:20:2]
            if has_primaries and has_luminance and all(d > 0 for d in dens):
                red = (vals[0] / vals[1], vals[2] / vals[3])
                green = (vals[4] / vals[5], vals[6] / vals[7])
                blue = (vals[8] / vals[9], vals[10] / vals[11])
                wp = (vals[12] / vals[13], vals[14] / vals[15])
                min_candidate = vals[16] / vals[17]
                max_candidate = vals[18] / vals[19]
                if max_candidate > 0.0 and min_candidate >= 0.0:
                    primaries = (red, green, blue)
                    white_point = wp
                    min_lum = min_candidate
                    max_lum = max_candidate
                    has_md = True

    max_cll = 0
    max_fall = 0
    cll_entry = side_data.get("CONTENT_LIGHT_LEVEL")
    if cll_entry is not None:
        raw = bytes(cll_entry)
        if len(raw) >= 8:
            max_cll, max_fall = struct.unpack("<II", raw[:8])

    if not has_md and max_cll <= 0:
        return None
    return HdrMetadata(
        content_light=ContentLight(max_cll=float(max_cll), max_fall=float(max_fall)),
        max_luminance=max_lum,
        min_luminance=min_lum,
        primaries=primaries,
        white_point=white_point,
        has_mastering_display=has_md,
        light_known_upfront=True,
    )


# Pixels processed per row chunk in ``SdrToHdr.__call__``: 4 Mi px splits 4K frames into
# two chunks (and 8K into eight), keeping intermediate allocations bounded while staying
# within ~1.5 % of unchunked 4K MPS speed (0.5M-2M chunks cost +11 % to +21 %).
SDR_TO_HDR_CHUNK_PIXELS = 4_194_304


def _mul_3x3(pixels: torch.Tensor, matrix: torch.Tensor) -> torch.Tensor:
    """Multiply RGB/XYZ triples (last axis) by a 3x3 matrix using elementwise ops.

    Avoids tall ``[N, 3] @ [3, 3]`` GEMMs, which ROCm 7.2 ``gfx1200`` (RX 9060) corrupts
    past row 524,288.
    """
    c0, c1, c2 = pixels[..., 0], pixels[..., 1], pixels[..., 2]
    out = torch.empty_like(pixels)
    for col in range(3):
        channel = c0 * matrix[0, col]
        channel.addcmul_(c1, matrix[1, col])
        channel.addcmul_(c2, matrix[2, col])
        out[..., col] = channel
    return out


@dataclass
class SdrToHdr:
    """Converts SDR BT.709 RGB frames to BT.2020 HDR R'G'B' (float32 in [0, 1]).

    ``transfer`` is ``"pq"`` or ``"hlg"``; the float32 frames are what LocalSR's HDR
    encoders take. With ``bt709_source`` off the input is taken to be BT.2020 already.
    The converted frames' MaxCLL and MaxFALL collect in ``content_light``.
    """

    transfer: str = "pq"
    strength: float = 0.0
    bt709_source: bool = True
    device: str = "cpu"
    content_light: ContentLight = field(default_factory=ContentLight)

    def __post_init__(self) -> None:
        if self.transfer not in {"pq", "hlg"}:
            raise ValueError("SDR to HDR writes PQ or HLG.")
        self.curve = curve_for_strength(self.strength)
        to_xyz = METHOD_C_RGB_TO_XYZ @ (BT709_TO_BT2020 if self.bt709_source else np.eye(3))
        self._device = torch.device(self.device)
        dtype = torch.float32
        self._to_xyz = torch.tensor(to_xyz.T, dtype=dtype, device=self._device)
        self._to_rgb = torch.tensor(METHOD_C_XYZ_TO_RGB.T, dtype=dtype, device=self._device)
        # BT.1886 display light of the 256 8-bit levels.
        levels = torch.arange(256, dtype=torch.float64) / 255.0
        self._levels = (levels**2.4 * SDR_WHITE).to(dtype=dtype, device=self._device)
        self._levels_emb = self._levels.unsqueeze(-1)
        self._bt2020_luma = torch.tensor(BT2020_LUMINANCE, dtype=dtype, device=self._device)

    @property
    def hdr_format(self) -> str:
        return "PQ" if self.transfer == "pq" else "HLG"

    def metadata(self) -> HdrMetadata | None:
        """HDR10 static metadata for PQ; HLG carries none."""
        return HdrMetadata(self.content_light) if self.transfer == "pq" else None

    @torch.inference_mode()
    def display_light(self, rgb: np.ndarray) -> torch.Tensor:
        """HDR display light in cd/m2 (BT.2020 RGB) of one HxWx3 SDR frame."""
        source = np.ascontiguousarray(rgb)
        if source.dtype == np.uint16 and not hasattr(torch, "uint16"):
            # PyTorch < 2.3 has no uint16 tensor dtype; int32 holds 0..65535 losslessly.
            source = source.astype(np.int32)
        pixels = torch.from_numpy(source).to(self._device)
        if rgb.dtype == np.uint8:
            # F.embedding accepts int32 indices directly, avoiding an int64 index copy
            # that doubles temporary memory and trips MPS's 10 MiB large-heap threshold.
            idx = pixels.to(torch.int32)
            del pixels
            light = F.embedding(idx, self._levels_emb).squeeze(-1)
            del idx
        else:
            scale = 65535.0 if rgb.dtype == np.uint16 else 1.0
            if self._device.type == "cpu" and rgb.dtype == np.float32:
                # On CPU, from_numpy().to("cpu") aliases rgb; copy before in-place ops.
                light = pixels.clone()
            else:
                light = pixels.float()
            del pixels
            if scale != 1.0:
                light.div_(scale)
            light.clamp_(0.0, 1.0).pow_(2.4).mul_(SDR_WHITE)
        # BT.2446-1 § 6.2 with alpha = 0: the crosstalk matrices of eqs. (2) and (14) are
        # the identity. That is the Report's exact inverse of its tone mapping without the
        # desaturation, and none is needed, as no channel can pass the peak: each channel
        # is scaled by the luminance ratio, which is largest at white. Yxy keeps x and y,
        # so eqs. (3), (4), (11)-(13) reduce to scaling XYZ by that ratio.
        xyz = _mul_3x3(light, self._to_xyz)
        del light
        y_sdr = xyz[..., 1]
        y_hdr = self.curve.inverse(y_sdr)
        ratio = torch.where(
            y_sdr > 0,
            y_hdr.div_(y_sdr.clamp_min(1e-30)),
            1.0 / self.curve.k1,
        )
        del y_hdr
        xyz.mul_(ratio[..., None])
        del ratio
        out = _mul_3x3(xyz, self._to_rgb)
        del xyz
        return out.clamp_min_(0.0)

    @torch.inference_mode()
    def __call__(self, rgb: np.ndarray) -> np.ndarray:
        height, width = rgb.shape[:2]
        if height == 0 or width == 0:
            return np.empty(rgb.shape, dtype=np.float32)
        chunk_rows = max(1, SDR_TO_HDR_CHUNK_PIXELS // max(1, width))
        if chunk_rows >= height:
            light = self.display_light(rgb)
            brightest = light.amax(dim=-1)
            self.content_light.add(brightest)
            del brightest
            signal = (
                pq_inverse_eotf(light, inplace=True)
                if self.transfer == "pq"
                else hlg_inverse_eotf(light, inplace=True, weights=self._bt2020_luma)
            )
            return signal.clamp_(0.0, 1.0).cpu().numpy()

        out = np.empty((height, width, 3), dtype=np.float32)
        out_tensor = torch.from_numpy(out)
        frame_max: torch.Tensor | None = None
        frame_sum: torch.Tensor | None = None
        for row in range(0, height, chunk_rows):
            end = min(height, row + chunk_rows)
            light = self.display_light(rgb[row:end])
            brightest = light.amax(dim=-1)
            chunk_max = brightest.max()
            chunk_sum = brightest.float().sum()
            del brightest
            frame_max = chunk_max if frame_max is None else torch.maximum(frame_max, chunk_max)
            frame_sum = chunk_sum if frame_sum is None else frame_sum + chunk_sum
            signal = (
                pq_inverse_eotf(light, inplace=True)
                if self.transfer == "pq"
                else hlg_inverse_eotf(light, inplace=True, weights=self._bt2020_luma)
            )
            out_tensor[row:end].copy_(signal.clamp_(0.0, 1.0))
            del light, signal
        assert frame_max is not None and frame_sum is not None
        self.content_light.max_cll = max(self.content_light.max_cll, float(frame_max))
        self.content_light.max_fall = max(
            self.content_light.max_fall, float(frame_sum) / float(height * width)
        )
        return out
