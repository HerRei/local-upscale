"""Source-driven, model-independent video de-flicker and static shimmer stabiliser.

Stage A estimates a smooth spatial gain map from optical-flow-aligned source
frames in a configurable shot window (default +-3 frames) to remove source
exposure/illumination flicker while preserving clean clips (via a soft dead
zone), permanent lighting steps, and short camera flash spikes.

Stage B runs a source-gated recursive blend in output space (computed in torch
on the job's accelerator when available, else CPU) to suppress per-frame
synthesis shimmer without ghosting moving objects or crossing scene cuts. The
previous output follows the source's optical flow, so pans and camera shake are
steadied too instead of being blended with where the picture was a frame ago.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass

import cv2
import numpy as np
import torch
import torch.nn.functional as F

from .video_io import TimedVideoFrame

ANALYSIS_MAX_DIMENSION = 640
CUT_LUMA_SIZE = (64, 48)
CUT_THRESHOLD = 25.0

STAGE_A_GRID = (16, 12)  # (width_blocks, height_blocks)
# Stage A only needs a 16x12 grid of gains, so it measures on a quarter of the analysis
# pixels: optical flow is the dominant cost and scales with the pixel count.
STAGE_A_MAX_DIMENSION = 320
STAGE_A_RADIUS = 3
STAGE_A_MIN_RADIUS = 1
STAGE_A_MAX_RADIUS = 9
STAGE_A_DEADZONE = 0.01
STAGE_A_GAIN_MIN = 0.6
STAGE_A_GAIN_MAX = 1.65
STAGE_A_MAD_MAX = 0.05
STAGE_A_FLASH_MIN_EXCESS = 0.14
STAGE_A_FLASH_LOG_JUMP = 0.28
STAGE_A_FLASH_SIGMA = 4.0
STAGE_A_FLASH_MAX_FRAMES = 2
STAGE_A_STEP_LOG_JUMP = 0.18
STAGE_A_STEP_SIGMA = 4.0

STAGE_B_A = 0.8
STAGE_B_K = 2.0
# Stage B follows the source's optical flow, so a pan or a shaky camera is blended with the
# previous output where it now is, not where it was. Flow below the dead zone (analysis px)
# counts as still: resampling a still shot every frame would soften it.
STAGE_B_FLOW_DEADZONE = 0.15
_EPS = 1.0
_LUMA_VALID_LOW = 16.0
_LUMA_VALID_HIGH = 240.0
_EROSION_KERNEL = np.ones((3, 3), np.uint8)


@dataclass(frozen=True)
class AnalysisFrame:
    """Compact source-frame summary used by Stage A and Stage B analysis."""

    y: np.ndarray
    gray: np.ndarray
    y64: np.ndarray
    log_y: np.ndarray
    # Stage A copies (longer edge <= STAGE_A_MAX_DIMENSION).
    a_y: np.ndarray
    a_gray: np.ndarray
    a_log_y: np.ndarray


def _luma(rgb: np.ndarray) -> np.ndarray:
    rgb_f = rgb.astype(np.float32, copy=False)
    return 0.299 * rgb_f[..., 0] + 0.587 * rgb_f[..., 1] + 0.114 * rgb_f[..., 2]


def _require_uint8_rgb(rgb: np.ndarray, label: str) -> None:
    if rgb.dtype != np.uint8:
        raise ValueError(f"De-flicker requires 8-bit uint8 RGB frames ({label} has {rgb.dtype}).")


def prepare_analysis_frame(rgb: np.ndarray) -> AnalysisFrame:
    """Downscale ``rgb`` so its longer edge is at most 640 px and extract luma buffers."""
    _require_uint8_rgb(rgb, "source frame")
    height, width = rgb.shape[:2]
    longest = max(height, width)
    if longest > ANALYSIS_MAX_DIMENSION:
        scale = ANALYSIS_MAX_DIMENSION / float(longest)
        target_size = (max(1, round(width * scale)), max(1, round(height * scale)))
        small = cv2.resize(rgb, target_size, interpolation=cv2.INTER_AREA)
    else:
        small = rgb
    y = _luma(small)
    gray = cv2.cvtColor(small, cv2.COLOR_RGB2GRAY)
    y64 = cv2.resize(y, CUT_LUMA_SIZE, interpolation=cv2.INTER_AREA)
    log_y = np.log(y + _EPS)
    small_h, small_w = y.shape
    if max(small_h, small_w) > STAGE_A_MAX_DIMENSION:
        a_scale = STAGE_A_MAX_DIMENSION / float(max(small_h, small_w))
        a_size = (max(1, round(small_w * a_scale)), max(1, round(small_h * a_scale)))
        a_y = cv2.resize(y, a_size, interpolation=cv2.INTER_AREA)
        a_gray = cv2.resize(gray, a_size, interpolation=cv2.INTER_AREA)
        a_log_y = np.log(a_y + _EPS)
    else:
        a_y, a_gray, a_log_y = y, gray, log_y
    return AnalysisFrame(
        y=y, gray=gray, y64=y64, log_y=log_y, a_y=a_y, a_gray=a_gray, a_log_y=a_log_y
    )


def resolve_deflicker_device(device_str: str) -> torch.device:
    """Run output-size maths on cuda/mps/xpu when available; fall back to CPU."""
    from .hardware import mps_usable

    kind = device_str.split(":", 1)[0].lower()
    if kind == "cuda" and torch.cuda.is_available():
        return torch.device(device_str)
    if kind == "mps" and mps_usable():
        return torch.device("mps")
    if kind == "xpu" and hasattr(torch, "xpu") and torch.xpu.is_available():
        return torch.device(device_str)
    return torch.device("cpu")


def is_scene_cut(prev_y64: np.ndarray, curr_y64: np.ndarray) -> bool:
    """Return True when gain-compensated 64x48 luma differs beyond the cut threshold."""
    gain = (float(prev_y64.mean()) + _EPS) / (float(curr_y64.mean()) + _EPS)
    return bool(np.abs(prev_y64 - curr_y64 * gain).mean() > CUT_THRESHOLD)


def _log_frame_luma(frame: AnalysisFrame) -> float:
    return float(np.log(float(frame.y64.mean()) + _EPS))


def _is_flash_spike(
    same_shot: list[tuple[int, AnalysisFrame]],
    target_index: int,
    target_log_ratio: float | None = None,
) -> bool:
    """Detect an isolated 1-2 frame bright camera flash spike relative to a steady baseline."""
    if len(same_shot) < 3:
        return False
    indices = [idx for idx, _ in same_shot]
    try:
        pos = indices.index(target_index)
    except ValueError:
        return False
    ms = np.array([_log_frame_luma(af) for _, af in same_shot], dtype=np.float64)
    m_target = float(ms[pos])
    m_med = float(np.median(ms))
    excess = m_target - m_med
    if excess < STAGE_A_FLASH_MIN_EXCESS:
        return False
    threshold = m_med + 0.5 * excess
    elevated = [indices[i] for i in range(len(indices)) if ms[i] > threshold]
    baseline = ms[ms <= threshold]
    max_flash_len = min(STAGE_A_FLASH_MAX_FRAMES, (len(same_shot) - 1) // 2)
    if not elevated or len(elevated) > max_flash_len or len(baseline) < 2:
        return False
    # A flash is a single contiguous bright burst bracketed by baseline frames on both sides.
    if elevated[-1] - elevated[0] + 1 != len(elevated):
        return False
    if elevated[0] <= indices[0] or elevated[-1] >= indices[-1]:
        return False
    b_med = float(np.median(baseline))
    b_mad = float(np.median(np.abs(baseline - b_med)))
    b_spread = max(1.4826 * b_mad, float(np.std(baseline)))
    base_diffs = np.abs(np.diff(baseline))
    b_jitter = float(np.mean(base_diffs)) if base_diffs.size else 0.0
    spread = max(b_spread, b_jitter)
    jump = m_target - b_med
    if target_log_ratio is not None:
        # On bright scenes where flash highlights clip to 255, unclipped pixels still show the true jump.
        jump = max(jump, -target_log_ratio)
    return bool(jump >= STAGE_A_FLASH_LOG_JUMP and jump >= STAGE_A_FLASH_SIGMA * spread)


def _lighting_step_segment(
    same_shot: list[tuple[int, AnalysisFrame]],
    target_index: int,
) -> list[tuple[int, AnalysisFrame]]:
    """Keep only the side of a clean permanent lighting step change containing ``target_index``."""
    if len(same_shot) < 4:
        return same_shot
    indices = [idx for idx, _ in same_shot]
    try:
        pos = indices.index(target_index)
    except ValueError:
        return same_shot
    ms = np.array([_log_frame_luma(af) for _, af in same_shot], dtype=np.float64)
    best_split: int | None = None
    best_step = 0.0
    for split in range(1, len(ms)):
        left = ms[:split]
        right = ms[split:]
        step = abs(float(np.median(right)) - float(np.median(left)))
        if step < STAGE_A_STEP_LOG_JUMP:
            continue
        spread = max(float(np.std(left)), float(np.std(right)))
        if step >= STAGE_A_STEP_SIGMA * spread and step > best_step:
            best_step = step
            best_split = split
    if best_split is None:
        return same_shot
    return same_shot[:best_split] if pos < best_split else same_shot[best_split:]


def _optical_flow(preset: int | None):
    """DIS optical flow, or None when this OpenCV build has no video module.

    Packaged OpenCV is built with a short module list; looking the constants up at
    import time would stop the whole worker from starting when one is missing.
    """
    create = getattr(cv2, "DISOpticalFlow_create", None)
    if create is None:
        return None
    if preset is None:
        preset = getattr(cv2, "DISOPTICAL_FLOW_PRESET_FAST", None)
        if preset is None:
            return None
    return create(preset)


class _DeflickerProcessor:
    """Stateful streaming Stage A + Stage B processor for a single video job."""

    def __init__(
        self,
        *,
        device_str: str = "cpu",
        flow_preset: int | None = None,
    ) -> None:
        self.device = resolve_deflicker_device(device_str)
        # Without optical flow, neighbours are compared unaligned; the per-block spread
        # check then rejects moving blocks, which fall back to the frame's global ratio.
        self._dis = _optical_flow(flow_preset)
        self._grid_shape: tuple[int, int] | None = None
        self._grid_x: np.ndarray | None = None
        self._grid_y: np.ndarray | None = None
        self._prev_out: torch.Tensor | None = None
        self._vbar: np.ndarray | None = None
        self._prev_v_src: np.ndarray | None = None
        self._prev_gray: np.ndarray | None = None
        # Stage B needs one flow per frame at up to 640 px; the ultrafast preset scored the
        # same on the lane 399 clips for about a third of the time.
        self._dis_motion = _optical_flow(getattr(cv2, "DISOPTICAL_FLOW_PRESET_ULTRAFAST", None))
        self._b_grid_shape: tuple[int, int] | None = None
        self._b_grid: tuple[np.ndarray, np.ndarray] | None = None
        self._out_base: torch.Tensor | None = None
        self._sigmas: deque[float] = deque(maxlen=10)

    def _warp_grid(self, height: int, width: int) -> tuple[np.ndarray, np.ndarray]:
        if self._grid_shape != (height, width) or self._grid_x is None or self._grid_y is None:
            self._grid_x, self._grid_y = np.meshgrid(
                np.arange(width, dtype=np.float32),
                np.arange(height, dtype=np.float32),
            )
            self._grid_shape = (height, width)
        return self._grid_x, self._grid_y

    def _block_log_ratio(self, target: AnalysisFrame, neighbour: AnalysisFrame) -> np.ndarray:
        gw, gh = STAGE_A_GRID
        height, width = target.a_y.shape
        if self._dis is not None and height >= 12 and width >= 12:
            flow = self._dis.calc(target.a_gray, neighbour.a_gray, None)
            grid_x, grid_y = self._warp_grid(height, width)
            yu = cv2.remap(
                neighbour.a_y,
                grid_x + flow[..., 0],
                grid_y + flow[..., 1],
                cv2.INTER_LINEAR,
                borderMode=cv2.BORDER_REPLICATE,
            )
        else:
            yu = neighbour.a_y

        valid = (
            (target.a_y > _LUMA_VALID_LOW)
            & (target.a_y < _LUMA_VALID_HIGH)
            & (yu > _LUMA_VALID_LOW)
            & (yu < _LUMA_VALID_HIGH)
        )
        if not valid.any():
            return np.zeros((gh, gw), dtype=np.float32)

        ratio = np.full((height, width), np.nan, dtype=np.float32)
        ratio[valid] = np.log(yu[valid] + _EPS) - target.a_log_y[valid]
        global_med = float(np.median(ratio[valid]))
        result = np.full((gh, gw), global_med, dtype=np.float32)

        bh, bw = height // gh, width // gw
        if bh > 0 and bw > 0:
            cropped_r = (
                ratio[: gh * bh, : gw * bw]
                .reshape(gh, bh, gw, bw)
                .transpose(0, 2, 1, 3)
                .reshape(gh, gw, bh * bw)
            )
            cropped_v = (
                valid[: gh * bh, : gw * bw]
                .reshape(gh, bh, gw, bw)
                .transpose(0, 2, 1, 3)
                .reshape(gh, gw, bh * bw)
            )
            counts = cropped_v.sum(axis=-1)
            all_valid = counts == (bh * bw)
            if all_valid.any():
                blocks = cropped_r[all_valid]
                med = np.median(blocks, axis=-1)
                mad = np.median(np.abs(blocks - med[:, None]), axis=-1)
                result[all_valid] = np.where(mad < STAGE_A_MAD_MAX, med, global_med)
            partial = (~all_valid) & (counts > 0.5 * bh * bw)
            if partial.any():
                pj, pi = np.where(partial)
                for j, i in zip(pj.tolist(), pi.tolist(), strict=True):
                    block = cropped_r[j, i][cropped_v[j, i]]
                    med = float(np.median(block))
                    if float(np.median(np.abs(block - med))) < STAGE_A_MAD_MAX:
                        result[j, i] = med
        return result

    def stage_a_gain(
        self,
        target: AnalysisFrame,
        target_shot: int,
        neighbours: Iterable[tuple[int, AnalysisFrame, int]],
        target_index: int,
        radius: int = STAGE_A_RADIUS,
    ) -> tuple[np.ndarray, bool]:
        """Estimate the Stage A (12, 16) multiplicative gain map and flash flag for ``target``."""
        gw, gh = STAGE_A_GRID
        same_shot = sorted(
            ((idx, frame) for idx, frame, shot_id in neighbours if shot_id == target_shot),
            key=lambda item: item[0],
        )
        if _is_flash_spike(same_shot, target_index):
            return np.ones((gh, gw), dtype=np.float32), True

        segment = _lighting_step_segment(same_shot, target_index)
        ratios: dict[int, np.ndarray] = {}
        for idx, frame in segment:
            if idx == target_index:
                ratios[idx] = np.zeros((gh, gw), dtype=np.float32)
            else:
                ratios[idx] = self._block_log_ratio(target, frame)

        if len(ratios) > 1:
            med_ratio = float(np.median(np.stack(list(ratios.values())), axis=0).mean())
            if _is_flash_spike(same_shot, target_index, target_log_ratio=med_ratio):
                return np.ones((gh, gw), dtype=np.float32), True

        clean_segment = [
            idx for idx, _ in segment if idx == target_index or not _is_flash_spike(same_shot, idx)
        ]
        if len(clean_segment) <= 1:
            return np.ones((gh, gw), dtype=np.float32), False

        # Trapezoidal temporal weights (0.5 at +-radius endpoints, 1.0 interior) avoid
        # bimodal median overshoot on sine/step flicker while preserving linear ramps.
        weights = np.array(
            [0.5 if abs(idx - target_index) == radius else 1.0 for idx in clean_segment],
            dtype=np.float32,
        )
        stack = np.stack([ratios[idx] for idx in clean_segment], axis=0)
        centre = ((stack * weights[:, None, None]).sum(axis=0) / float(weights.sum())).astype(
            np.float32
        )
        centre = cv2.medianBlur(centre, 3)
        shrunk = np.sign(centre) * np.maximum(0.0, np.abs(centre) - STAGE_A_DEADZONE)
        gain = np.clip(np.exp(shrunk), STAGE_A_GAIN_MIN, STAGE_A_GAIN_MAX).astype(np.float32)
        return gain, False

    def _stage_b_grid(self, height: int, width: int) -> tuple[np.ndarray, np.ndarray]:
        if self._b_grid_shape != (height, width) or self._b_grid is None:
            gx, gy = np.meshgrid(
                np.arange(width, dtype=np.float32), np.arange(height, dtype=np.float32)
            )
            self._b_grid = (gx, gy)
            self._b_grid_shape = (height, width)
        return self._b_grid

    def _out_grid(self, out_h: int, out_w: int) -> torch.Tensor:
        if self._out_base is None or self._out_base.shape[1:3] != (out_h, out_w):
            ys = (torch.arange(out_h, dtype=torch.float32, device=self.device) + 0.5) * (
                2.0 / out_h
            ) - 1.0
            xs = (torch.arange(out_w, dtype=torch.float32, device=self.device) + 0.5) * (
                2.0 / out_w
            ) - 1.0
            gy, gx = torch.meshgrid(ys, xs, indexing="ij")
            self._out_base = torch.stack((gx, gy), dim=-1).unsqueeze(0)
        return self._out_base

    def _motion_compensated_state(
        self, gray: np.ndarray, out_h: int, out_w: int
    ) -> tuple[torch.Tensor, np.ndarray, np.ndarray]:
        """Previous output, smoothed luma and source luma, moved along the source flow."""
        assert self._prev_out is not None
        assert self._vbar is not None
        assert self._prev_v_src is not None
        unchanged = (self._prev_out, self._vbar, self._prev_v_src)
        prev_gray = self._prev_gray
        if (
            self._dis_motion is None
            or prev_gray is None
            or prev_gray.shape != gray.shape
            or min(gray.shape) < 12
        ):
            return unchanged
        # flow[y, x] points from a pixel of the current frame to the same point in the previous one.
        flow = self._dis_motion.calc(gray, prev_gray, None)
        flow[np.hypot(flow[..., 0], flow[..., 1]) < STAGE_B_FLOW_DEADZONE] = 0.0
        if not flow.any():
            return unchanged
        ah, aw = gray.shape
        gx, gy = self._stage_b_grid(ah, aw)
        map_x, map_y = gx + flow[..., 0], gy + flow[..., 1]
        vbar = cv2.remap(
            self._vbar, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
        )
        prev_v = cv2.remap(
            self._prev_v_src, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE
        )
        flow_t = torch.from_numpy(np.ascontiguousarray(flow)).to(self.device)
        flow_t = flow_t.permute(2, 0, 1).unsqueeze(0)
        if (ah, aw) != (out_h, out_w):
            flow_t = F.interpolate(
                flow_t, size=(out_h, out_w), mode="bilinear", align_corners=False
            )
        # Analysis pixels to normalised output coordinates: x_n = 2 * x / width.
        scale = torch.tensor([2.0 / aw, 2.0 / ah], dtype=torch.float32, device=self.device)
        grid = self._out_grid(out_h, out_w) + flow_t.permute(0, 2, 3, 1) * scale
        prev_out = F.grid_sample(
            self._prev_out,
            grid,
            mode="bilinear",
            padding_mode="border",
            align_corners=False,
        )
        return prev_out, vbar, prev_v

    def apply_frame(
        self,
        out_rgb: np.ndarray,
        analysis: AnalysisFrame,
        gain: np.ndarray,
        is_cut: bool,
        *,
        is_flash: bool = False,
    ) -> np.ndarray:
        """Apply Stage A gain and Stage B recursive shimmer stabilisation."""
        if is_flash:
            # Leave camera flash frames untouched and avoid polluting Stage B state with
            # clipped highlights that would echo onto the frame after the flash.
            return out_rgb
        has_gain = bool(np.any(gain != 1.0))
        all_gain = has_gain and bool(np.all(gain != 1.0))
        ah, aw = analysis.y.shape
        v_t = (
            analysis.y * cv2.resize(gain, (aw, ah), interpolation=cv2.INTER_LINEAR)
            if has_gain
            else analysis.y
        )

        out_h, out_w = out_rgb.shape[:2]
        with torch.no_grad():
            out_tensor = (
                torch.from_numpy(np.ascontiguousarray(out_rgb))
                .to(self.device)
                .permute(2, 0, 1)
                .unsqueeze(0)
                .to(torch.float32)
            )
            if has_gain:
                gain_tensor = (
                    torch.from_numpy(gain).to(self.device).view(1, 1, gain.shape[0], gain.shape[1])
                )
                gm = F.interpolate(
                    gain_tensor, size=(out_h, out_w), mode="bilinear", align_corners=False
                )
                p_t = out_tensor * gm
            else:
                gm = None
                p_t = out_tensor

            reset = (
                self._prev_out is None
                or self._vbar is None
                or self._prev_v_src is None
                or is_cut
                or self._prev_out.shape != p_t.shape
            )
            if reset:
                o_t = p_t
                self._vbar = v_t.copy()
                self._sigmas.clear()
            else:
                assert self._prev_out is not None
                assert self._vbar is not None
                assert self._prev_v_src is not None
                prev_out, vbar_prev, prev_v_src = self._motion_compensated_state(
                    analysis.gray, out_h, out_w
                )
                d0 = v_t - prev_v_src
                d0 = d0 - float(np.median(d0))
                s_t = max(1.0, 1.4826 * float(np.median(np.abs(d0))))
                if self._sigmas:
                    s_t = min(s_t, 1.5 * float(np.median(self._sigmas)))
                self._sigmas.append(s_t)

                ok_px = (
                    (vbar_prev > _LUMA_VALID_LOW)
                    & (vbar_prev < _LUMA_VALID_HIGH)
                    & (v_t > _LUMA_VALID_LOW)
                    & (v_t < _LUMA_VALID_HIGH)
                )
                kk = (
                    float(np.median((v_t[ok_px] + _EPS) / (vbar_prev[ok_px] + _EPS)))
                    if ok_px.any()
                    else 1.0
                )
                prev_v = vbar_prev * kk
                diff = cv2.blur(np.abs(v_t - prev_v), (3, 3))
                conf = np.exp(-((diff / (STAGE_B_K * s_t)) ** 2)).astype(np.float32)
                conf[diff > 4.0 * s_t] = 0.0
                conf = cv2.erode(conf * STAGE_B_A, _EROSION_KERNEL)
                self._vbar = conf * prev_v + (1.0 - conf) * v_t

                conf_tensor = torch.from_numpy(conf).to(self.device).view(1, 1, ah, aw)
                cu = (
                    F.interpolate(
                        conf_tensor, size=(out_h, out_w), mode="bilinear", align_corners=False
                    )
                    if (ah, aw) != (out_h, out_w)
                    else conf_tensor
                )
                o_t = torch.lerp(p_t, prev_out * kk, cu)

            self._prev_out = o_t
            self._prev_v_src = v_t
            self._prev_gray = analysis.gray

            if reset and not has_gain:
                return out_rgb

            if has_gain:
                dither = torch.empty(
                    (1, 1, out_h, out_w), dtype=torch.float32, device=self.device
                ).uniform_(-0.5, 0.5)
                if all_gain:
                    to_u8 = o_t + dither
                else:
                    assert gm is not None
                    to_u8 = torch.where(gm != 1.0, o_t + dither, o_t)
            else:
                to_u8 = o_t

            return (
                to_u8.clamp(0.0, 255.0)
                .round()
                .to(torch.uint8)
                .squeeze(0)
                .permute(1, 2, 0)
                .contiguous()
                .cpu()
                .numpy()
            )

    def close(self) -> None:
        self._prev_out = None
        self._vbar = None
        self._prev_v_src = None
        self._prev_gray = None
        self._out_base = None
        self._sigmas.clear()


def _pixels(frame: TimedVideoFrame | np.ndarray) -> np.ndarray:
    return frame.rgb if isinstance(frame, TimedVideoFrame) else frame


def _with_pixels(
    frame: TimedVideoFrame | np.ndarray, rgb: np.ndarray
) -> TimedVideoFrame | np.ndarray:
    return frame.with_pixels(rgb) if isinstance(frame, TimedVideoFrame) else rgb


def deflicker_stream(
    frames: Iterable[tuple[TimedVideoFrame | np.ndarray, AnalysisFrame | np.ndarray]],
    *,
    window: int = STAGE_A_RADIUS,
    device_str: str = "cpu",
    cancel_event: threading.Event | None = None,
    on_frame: Callable[[int], None] | None = None,
    keep: Callable[[], bool] | None = None,
    flow_preset: int | None = None,
    diagnostics: list[tuple[np.ndarray, bool]] | None = None,
) -> Iterator[TimedVideoFrame | np.ndarray]:
    """Stream-deflicker ``(output_frame, source_or_analysis)`` pairs with bounded memory.

    Holds at most a ``window``-frame look-ahead of output frames and a +-``window``
    window of compact <=640 px analysis frames (clamped to 1..9). Preserves frame
    timing/metadata, progress callbacks, and keep/discard stop semantics.
    """
    radius = max(STAGE_A_MIN_RADIUS, min(STAGE_A_MAX_RADIUS, int(window)))
    processor = _DeflickerProcessor(device_str=device_str, flow_preset=flow_preset)
    output_buffer: deque[tuple[int, TimedVideoFrame | np.ndarray]] = deque()
    analysis_window: deque[tuple[int, AnalysisFrame, int, bool]] = deque()
    next_emit = 0
    last_index = -1
    shot_id = 0
    prev_y64: np.ndarray | None = None

    def keeping() -> bool:
        return keep is not None and keep()

    def cancelled_discard() -> bool:
        return cancel_event is not None and cancel_event.is_set() and not keeping()

    def emit_one(index: int) -> TimedVideoFrame | np.ndarray:
        out_idx, frame = output_buffer.popleft()
        assert out_idx == index
        target_entry = next(entry for entry in analysis_window if entry[0] == index)
        _, target_analysis, target_shot, is_cut = target_entry
        neighbours = [
            (idx, analysis, shot)
            for idx, analysis, shot, _ in analysis_window
            if index - radius <= idx <= index + radius
        ]
        gain, is_flash = processor.stage_a_gain(
            target_analysis, target_shot, neighbours, index, radius=radius
        )
        if diagnostics is not None:
            diagnostics.append((gain, is_cut))
        result_rgb = processor.apply_frame(
            _pixels(frame), target_analysis, gain, is_cut, is_flash=is_flash
        )
        min_analysis = max(0, index + 1 - radius)
        while analysis_window and analysis_window[0][0] < min_analysis:
            analysis_window.popleft()
        return _with_pixels(frame, result_rgb)

    stopped = False
    try:
        try:
            for stream_index, (frame, source) in enumerate(frames):
                if cancelled_discard():
                    raise InterruptedError("video job cancelled")
                _require_uint8_rgb(_pixels(frame), "output frame")
                analysis = (
                    source if isinstance(source, AnalysisFrame) else prepare_analysis_frame(source)
                )
                if prev_y64 is None:
                    is_cut = True
                else:
                    is_cut = is_scene_cut(prev_y64, analysis.y64)
                    if is_cut:
                        shot_id += 1
                prev_y64 = analysis.y64

                output_buffer.append((stream_index, frame))
                analysis_window.append((stream_index, analysis, shot_id, is_cut))
                last_index = stream_index

                while next_emit + radius <= stream_index:
                    if on_frame is not None:
                        on_frame(next_emit)
                    yield emit_one(next_emit)
                    next_emit += 1
        except InterruptedError:
            if not keeping():
                raise
            stopped = True

        while next_emit <= last_index:
            if cancelled_discard():
                raise InterruptedError("video job cancelled")
            if on_frame is not None:
                on_frame(next_emit)
            yield emit_one(next_emit)
            next_emit += 1

        if stopped:
            raise InterruptedError("video job cancelled")
    finally:
        output_buffer.clear()
        analysis_window.clear()
        processor.close()
