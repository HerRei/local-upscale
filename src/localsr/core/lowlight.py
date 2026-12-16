"""Low light (Labs): brighten a dark photo with HVI-CIDNet, run once on a reduced copy.

HVI-CIDNet looks at the whole photo once, reduced to at most `ANALYSIS_PIXELS` pixels with the
photo's own aspect (`SMALL_ANALYSIS_PIXELS` when the device has less than `FULL_ANALYSIS_BUDGET`
bytes for the step, see `analysis_pixels`; a smaller photo is used as it is). Its memory follows
the number of pixels it sees, so a square photo gets a shorter long side than a 4:3 one. When the
device or the system runs out of memory at the full size, the analysis runs once more at the
lighter one (`analyse_fitting`). Its look depends on the size it runs at; the job and the preview
patch, which takes the analysis of the whole photo, choose the size the same way, so the patch
shows what the saved photo gets.

From the reduced photo and the model's result, a colour guided filter (`COLOUR_RADIUS`,
`COLOUR_EPS`) fits for each analysis pixel an affine map from the photo's three colours to the
result's. The maps are upsampled and applied to the full-size photo in strips of `STRIP_ROWS`
rows, so the detail comes from the photo itself and no tile edge exists. The photo the maps are
applied to is first smoothed a little: each channel through a guided filter with itself as the
guide (`GUIDE_RADIUS`, eps ``(GUIDE_NOISE_MULTIPLE * sigma)^2``, sigma the photo's noise measured
from a Laplacian), so the brightening lifts less of the grain.

The strength blends in the gain domain, in linear light. G is the result's per-channel gain over
the photo, kept smooth with edges: a guided filter (`GAIN_RADIUS`, `GAIN_EPS`) of the log ratio on
a grid of a quarter of the photo's size, guided by the photo's log luminance, clamped to
`GAIN_MIN`..`GAIN_MAX`. Then ``result_s = srgb(lin(result) * G ** (s - 1))``: 1 is the whole
result, and towards 0 the result comes back to about the photo's own brightness; 0 itself leaves
the photo as it is and runs no model. No model runs again for another strength.

Pictures are channel-first float tensors with values 0..1 (sRGB), any bit depth: nothing here
rounds to 8 bits. The full-size picture and the result stay in system memory; the device holds
the analysis-size pictures, the model's activations and one strip at a time.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace

import torch
import torch.nn.functional as F

from localsr.core.live_preview import RegionReport

# The pixels the model sees at most: 1600 x 1200 for a 4:3 photo, 1386 x 1386 for a square one.
ANALYSIS_PIXELS = 1600 * 1200
# The lighter analysis: 1333 x 1000 for a 4:3 photo, 1155 x 1155 for a square one.
SMALL_ANALYSIS_PIXELS = 1333 * 1000
# The full analysis from this budget on. Measured at 12 MP (4:3) on an M1 Pro: the driver held up
# to 6.5 GB at 1600 x 1200 and 4.4 GB at 1333 x 1000; under a Metal cap the lighter analysis
# needed 4.5 GiB. On the CPU the model's peak was about 3.67 GB per analysed megapixel.
FULL_ANALYSIS_BUDGET = 7 * 10**9
# The model sees the photo raised to this power; 1.0 is the photo as it is.
GAMMA = 1.0
# The model's input is padded (mirrored) to a multiple of this.
MODEL_MULTIPLE = 8
COLOUR_RADIUS = 2
COLOUR_EPS = 1e-4
GUIDE_RADIUS = 2
GUIDE_NOISE_MULTIPLE = 2.0
GAIN_GRID = 4
GAIN_RADIUS = 6
GAIN_EPS = 0.02
GAIN_MIN = 1.0 / 32.0
GAIN_MAX = 64.0
# The radius of the box mean of the photo's linear light that guides the gain at full size.
GAIN_GUIDE_RADIUS = 2
STRIP_ROWS = 512
# The noise estimate reads every this-many-th Laplacian value.
NOISE_SAMPLE_STEP = 7
# What a log of zero light reads instead.
_LOG_FLOOR = 1e-3
# The self-guided filter's eps when the photo has no measurable noise (a flat picture).
_GUIDE_EPS_FLOOR = 1e-10
_REC709 = (0.2126, 0.7152, 0.0722)
# The share of system memory the CPU may give this step (a CPU has no allocator cap).
CPU_MEMORY_SHARE = 0.5
# Measured lighter-analysis peak on an Apple M1 Pro GPU under a Metal cap (4.5 GiB; failed at 4.4).
LIGHT_ANALYSIS_GPU_BYTES = int(4.5 * 1024**3)
# Measured CPU peak per analysed megapixel (2026-11-29). Kept conservative on Windows pending
# a measured 8 GB Windows CPU run.
CPU_PEAK_BYTES_PER_MP = 3.67e9
CPU_LIGHT_PEAK_BYTES = int(CPU_PEAK_BYTES_PER_MP * (SMALL_ANALYSIS_PIXELS / 1_000_000))
CPU_MIN_TOTAL_BYTES = int(CPU_LIGHT_PEAK_BYTES / CPU_MEMORY_SHARE)
# Catalog vram_estimate_mb (7450 MiB): Apple Silicon working-set floor (4.5 GiB / 0.62) and
# Intel XPU tested GPU rule.
MPS_MIN_WORKING_SET_BYTES = 7450 * 1024 * 1024
XPU_MIN_VRAM_BYTES = 7450 * 1024 * 1024

Step = Callable[[], None]


@dataclass(frozen=True)
class Analysis:
    """What the model made of the whole photo, enough to render any part of it.

    ``colour`` holds the colour guided filter's coefficients at the analysis size: for each
    output channel three weights of the photo's channels, then the three offsets (12 planes).
    ``gain`` holds the gain map's grey guided filter coefficients on the quarter-size grid
    (3 weights, 3 offsets), once a strength below 1 needed them.
    """

    height: int
    width: int
    # The pixel budget it was made at (`ANALYSIS_PIXELS` or `SMALL_ANALYSIS_PIXELS`).
    pixels: int
    sigma: float
    colour: torch.Tensor
    gain: torch.Tensor | None = None

    def to(self, device: torch.device | str) -> Analysis:
        return replace(
            self,
            colour=self.colour.to(device),
            gain=None if self.gain is None else self.gain.to(device),
        )


def _nothing() -> None:
    pass


def srgb_to_linear(x: torch.Tensor) -> torch.Tensor:
    return torch.where(x <= 0.04045, x / 12.92, ((x.clamp(min=0) + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(x: torch.Tensor) -> torch.Tensor:
    x = x.clamp(0, 1)
    return torch.where(x <= 0.0031308, x * 12.92, 1.055 * x ** (1 / 2.4) - 0.055)


def _luma(x: torch.Tensor) -> torch.Tensor:
    red, green, blue = _REC709
    return red * x[:, 0:1] + green * x[:, 1:2] + blue * x[:, 2:3]


def _box(x: torch.Tensor, radius: int) -> torch.Tensor:
    """Mean over a (2r+1)^2 window, the edge pixels repeated beyond the picture."""
    padded = F.pad(x, (radius, radius, radius, radius), mode="replicate")
    return F.avg_pool2d(padded, 2 * radius + 1, stride=1)


def _self_guided(x: torch.Tensor, radius: int, eps: float) -> torch.Tensor:
    """Edge-preserving smoothing: each channel through a guided filter guided by itself."""
    mean = _box(x, radius)
    variance = (_box(x * x, radius) - mean * mean).clamp(min=0)
    a = variance / (variance + eps)
    b = mean - a * mean
    return _box(a, radius) * x + _box(b, radius)


def _grey_coefficients(
    guide: torch.Tensor, target: torch.Tensor, radius: int, eps: float
) -> tuple[torch.Tensor, torch.Tensor]:
    """Guided filter of each channel of ``target`` by the one-channel ``guide``: the smoothed
    weights and offsets."""
    mean_guide = _box(guide, radius)
    mean_target = _box(target, radius)
    covariance = _box(guide * target, radius) - mean_guide * mean_target
    variance = _box(guide * guide, radius) - mean_guide * mean_guide
    a = covariance / (variance + eps)
    b = mean_target - a * mean_guide
    return _box(a, radius), _box(b, radius)


def _colour_coefficients(
    guide: torch.Tensor, target: torch.Tensor, radius: int, eps: float
) -> torch.Tensor:
    """Colour guided filter of the three channels of ``target`` by the three of ``guide``
    (1x3xHxW each): 12 planes, the weights of each output channel and then the offsets."""
    mean_guide = _box(guide, radius)
    mean_target = _box(target, radius)

    def covariance(i: int, j: int) -> torch.Tensor:
        return (
            _box(guide[:, i : i + 1] * guide[:, j : j + 1], radius)
            - mean_guide[:, i : i + 1] * mean_guide[:, j : j + 1]
        )

    s00, s01, s02 = covariance(0, 0) + eps, covariance(0, 1), covariance(0, 2)
    s11, s12, s22 = covariance(1, 1) + eps, covariance(1, 2), covariance(2, 2) + eps
    # The inverse of the symmetric 3x3 covariance, as its adjugate over the determinant.
    i00 = s11 * s22 - s12 * s12
    i01 = s02 * s12 - s01 * s22
    i02 = s01 * s12 - s02 * s11
    i11 = s00 * s22 - s02 * s02
    i12 = s01 * s02 - s00 * s12
    i22 = s00 * s11 - s01 * s01
    determinant = s00 * i00 + s01 * i01 + s02 * i02
    inverse = ((i00, i01, i02), (i01, i11, i12), (i02, i12, i22))
    weights: list[torch.Tensor] = []
    offsets: list[torch.Tensor] = []
    for channel in range(3):
        target_channel = target[:, channel : channel + 1]
        mean_channel = mean_target[:, channel : channel + 1]
        cross = [
            _box(guide[:, i : i + 1] * target_channel, radius)
            - mean_guide[:, i : i + 1] * mean_channel
            for i in range(3)
        ]
        a = [
            (inverse[i][0] * cross[0] + inverse[i][1] * cross[1] + inverse[i][2] * cross[2])
            / determinant
            for i in range(3)
        ]
        b = mean_channel - sum(a[i] * mean_guide[:, i : i + 1] for i in range(3))
        weights.extend(_box(value, radius) for value in a)
        offsets.append(_box(b, radius))
    return torch.cat(weights + offsets, 1)


def _upsample(
    maps: torch.Tensor, height: int, width: int, rows: tuple[int, int], columns: tuple[int, int]
) -> torch.Tensor:
    """The bilinear upsampling of ``maps`` to ``height`` x ``width`` (pixel centres aligned,
    edges held), only at the given rows and columns of the full size."""
    h, w = int(maps.shape[-2]), int(maps.shape[-1])
    if (h, w) == (height, width):
        return maps[:, :, rows[0] : rows[1], columns[0] : columns[1]]
    device = maps.device
    ys = (torch.arange(rows[0], rows[1], device=device, dtype=torch.float32) + 0.5) * (
        h / height
    ) - 0.5
    xs = (torch.arange(columns[0], columns[1], device=device, dtype=torch.float32) + 0.5) * (
        w / width
    ) - 0.5
    grid_y = ys / max(h - 1, 1) * 2 - 1
    grid_x = xs / max(w - 1, 1) * 2 - 1
    mesh_y, mesh_x = torch.meshgrid(grid_y, grid_x, indexing="ij")
    grid = torch.stack((mesh_x, mesh_y), -1)[None]
    return F.grid_sample(maps, grid, mode="bilinear", padding_mode="border", align_corners=True)


def _shrink(picture: torch.Tensor, height: int, width: int) -> torch.Tensor:
    """An antialiased bilinear reduction (1xCxHxW)."""
    if tuple(picture.shape[-2:]) == (height, width):
        return picture
    return F.interpolate(
        picture, size=(height, width), mode="bilinear", align_corners=False, antialias=True
    )


def strips(height: int) -> list[tuple[int, int]]:
    return [(top, min(height, top + STRIP_ROWS)) for top in range(0, height, STRIP_ROWS)]


def analysis_size(height: int, width: int, pixels: int) -> tuple[int, int]:
    """The size the model sees: about ``pixels`` pixels with the photo's aspect, or the photo's
    own size when it has no more."""
    if height * width <= pixels:
        return height, width
    factor = math.sqrt(pixels / (height * width))
    return max(1, round(height * factor)), max(1, round(width * factor))


def gain_grid(height: int, width: int) -> tuple[int, int]:
    return max(1, height // GAIN_GRID), max(1, width // GAIN_GRID)


def pixels_for(budget: int) -> int:
    return ANALYSIS_PIXELS if budget >= FULL_ANALYSIS_BUDGET else SMALL_ANALYSIS_PIXELS


@dataclass(frozen=True)
class LowLightPlan:
    """Weight-free Low light admission and analysis-size plan for one device."""

    admitted: bool
    execution_device: str
    pixels: int
    lighter: bool
    budget_bytes: int
    required_bytes: int
    available_bytes: int
    reason: str


def plan_lowlight(
    device: str,
    total_bytes: int,
    *,
    free_bytes: int | None = None,
    safe_memory: bool = False,
    host_total_bytes: int | None = None,
    host_free_bytes: int | None = None,
) -> LowLightPlan:
    """Decide whether Low light fits ``device`` and which analysis size it uses, without loading
    weights. Mirrors `analysis_budget` and `model_device` so every surface uses the same rule."""
    from localsr.core.inference import gpu_memory_headroom, mps_memory_fraction

    lower = device.lower()
    if lower.startswith(("directml:", "openvino:", "qnn")) or lower == "cpu":
        exec_device = "cpu"
        total = (
            host_total_bytes if (lower != "cpu" and host_total_bytes is not None) else total_bytes
        )
        free = host_free_bytes if (lower != "cpu" and host_free_bytes is not None) else free_bytes
    elif lower == "mps" or lower.startswith("mps:"):
        exec_device = "mps"
        total, free = total_bytes, free_bytes
    elif lower == "xpu" or lower.startswith("xpu:"):
        exec_device = "xpu"
        total, free = total_bytes, free_bytes
    elif lower == "rocm" or lower.startswith("rocm:"):
        exec_device = "rocm"
        total, free = total_bytes, free_bytes
    else:
        exec_device = "cuda"
        total, free = total_bytes, free_bytes

    if total <= 0:
        return LowLightPlan(
            admitted=False,
            execution_device=exec_device,
            pixels=SMALL_ANALYSIS_PIXELS,
            lighter=True,
            budget_bytes=0,
            required_bytes=0,
            available_bytes=0,
            reason="unknown_memory",
        )

    if exec_device == "cpu":
        budget = int(total * CPU_MEMORY_SHARE)
        pixels = pixels_for(budget)
        lighter = pixels == SMALL_ANALYSIS_PIXELS
        if total < CPU_MIN_TOTAL_BYTES:
            return LowLightPlan(
                admitted=False,
                execution_device="cpu",
                pixels=pixels,
                lighter=lighter,
                budget_bytes=budget,
                required_bytes=CPU_MIN_TOTAL_BYTES,
                available_bytes=total,
                reason="installed_ram_too_small",
            )
        if free is not None and free > 0 and free < CPU_LIGHT_PEAK_BYTES:
            return LowLightPlan(
                admitted=False,
                execution_device="cpu",
                pixels=pixels,
                lighter=lighter,
                budget_bytes=budget,
                required_bytes=CPU_LIGHT_PEAK_BYTES,
                available_bytes=free,
                reason="host_shortage",
            )
        return LowLightPlan(
            admitted=True,
            execution_device="cpu",
            pixels=pixels,
            lighter=lighter,
            budget_bytes=budget,
            required_bytes=CPU_LIGHT_PEAK_BYTES,
            available_bytes=free if (free is not None and free > 0) else total,
            reason="",
        )

    if exec_device == "mps":
        fraction = mps_memory_fraction(safe_memory)
        budget = int(total * fraction)
        pixels = pixels_for(budget)
        lighter = pixels == SMALL_ANALYSIS_PIXELS
        if total < MPS_MIN_WORKING_SET_BYTES or budget < LIGHT_ANALYSIS_GPU_BYTES:
            return LowLightPlan(
                admitted=False,
                execution_device="mps",
                pixels=pixels,
                lighter=lighter,
                budget_bytes=budget,
                required_bytes=MPS_MIN_WORKING_SET_BYTES,
                available_bytes=total,
                reason="installed_mac_too_small",
            )
        if free is not None and free > 0 and free < LIGHT_ANALYSIS_GPU_BYTES:
            return LowLightPlan(
                admitted=False,
                execution_device="mps",
                pixels=pixels,
                lighter=lighter,
                budget_bytes=budget,
                required_bytes=LIGHT_ANALYSIS_GPU_BYTES,
                available_bytes=free,
                reason="busy_mac",
            )
        return LowLightPlan(
            admitted=True,
            execution_device="mps",
            pixels=pixels,
            lighter=lighter,
            budget_bytes=budget,
            required_bytes=LIGHT_ANALYSIS_GPU_BYTES,
            available_bytes=free if (free is not None and free > 0) else total,
            reason="",
        )

    if exec_device == "xpu":
        headroom = gpu_memory_headroom(safe_memory)
        budget = int(total * headroom)
        pixels = pixels_for(budget)
        lighter = pixels == SMALL_ANALYSIS_PIXELS
        if total < XPU_MIN_VRAM_BYTES:
            return LowLightPlan(
                admitted=False,
                execution_device="xpu",
                pixels=pixels,
                lighter=lighter,
                budget_bytes=budget,
                required_bytes=XPU_MIN_VRAM_BYTES,
                available_bytes=total,
                reason="installed_gpu_too_small",
            )
        if free is not None and free > 0 and free < LIGHT_ANALYSIS_GPU_BYTES:
            return LowLightPlan(
                admitted=False,
                execution_device="xpu",
                pixels=pixels,
                lighter=lighter,
                budget_bytes=budget,
                required_bytes=LIGHT_ANALYSIS_GPU_BYTES,
                available_bytes=free,
                reason="busy_gpu",
            )
        return LowLightPlan(
            admitted=True,
            execution_device="xpu",
            pixels=pixels,
            lighter=lighter,
            budget_bytes=budget,
            required_bytes=XPU_MIN_VRAM_BYTES,
            available_bytes=free if (free is not None and free > 0) else total,
            reason="",
        )

    # Discrete CUDA / ROCm GPU branch: allocator headroom is 90 % (80 % in safe-memory mode),
    # so a 6 GB card (budget 5.4 GiB) passes the 4.5 GiB lighter analysis cleanly.
    headroom = gpu_memory_headroom(safe_memory)
    budget = int(total * headroom)
    pixels = pixels_for(budget)
    lighter = pixels == SMALL_ANALYSIS_PIXELS
    min_total = math.ceil(LIGHT_ANALYSIS_GPU_BYTES / headroom)
    if budget < LIGHT_ANALYSIS_GPU_BYTES:
        return LowLightPlan(
            admitted=False,
            execution_device=exec_device,
            pixels=pixels,
            lighter=lighter,
            budget_bytes=budget,
            required_bytes=min_total,
            available_bytes=total,
            reason="installed_gpu_too_small",
        )
    if free is not None and free > 0 and int(free * headroom) < LIGHT_ANALYSIS_GPU_BYTES:
        return LowLightPlan(
            admitted=False,
            execution_device=exec_device,
            pixels=pixels,
            lighter=lighter,
            budget_bytes=budget,
            required_bytes=min_total,
            available_bytes=free,
            reason="busy_gpu",
        )
    return LowLightPlan(
        admitted=True,
        execution_device=exec_device,
        pixels=pixels,
        lighter=lighter,
        budget_bytes=budget,
        required_bytes=min_total,
        available_bytes=free if (free is not None and free > 0) else total,
        reason="",
    )


def analysis_budget(device: torch.device, safe_memory: bool) -> int:
    """The memory this step may use on ``device``: on the Apple GPU the allocator cap the engine
    sets (a share of the recommended working set), on a CUDA, ROCm or XPU GPU the engine's
    headroom of its total memory, elsewhere (the CPU, where DirectML, OpenVINO and NPU devices
    run this model) `CPU_MEMORY_SHARE` of the system memory.

    Totals, not what is free at the moment: the job and the preview patch of a photo then choose
    the same analysis size, so the patch shows what the job saves.
    """
    from localsr.core.hardware import mps_usable
    from localsr.core.inference import gpu_memory_headroom, mps_memory_fraction

    if device.type == "mps" and mps_usable() and hasattr(torch.mps, "recommended_max_memory"):
        return int(torch.mps.recommended_max_memory() * mps_memory_fraction(safe_memory))
    if device.type in {"cuda", "xpu"}:
        try:
            if device.type == "cuda":
                total = torch.cuda.get_device_properties(device).total_memory
            else:
                total = torch.xpu.get_device_properties(device).total_memory
            return int(total * gpu_memory_headroom(safe_memory))
        except (AttributeError, AssertionError, RuntimeError):
            pass
    import psutil

    return int(psutil.virtual_memory().total * CPU_MEMORY_SHARE)


def analysis_pixels(device: torch.device, safe_memory: bool) -> int:
    return pixels_for(analysis_budget(device, safe_memory))


def model_device(device: str) -> torch.device:
    """Where the engine runs HVI-CIDNet for a job's device: DirectML, OpenVINO and NPU devices
    have no path for it and run it on the CPU (`CPU_ONLY_ON_OTHER_BACKENDS` in inference.py)."""
    if device.startswith(("directml:", "openvino:", "qnn")):
        return torch.device("cpu")
    return torch.device(device)


def free_device_memory(device: torch.device) -> None:
    """Give the allocator's cached blocks back, before the analysis is tried again."""
    import gc

    from localsr.core.hardware import mps_usable

    gc.collect()
    if device.type == "mps" and mps_usable():
        torch.mps.empty_cache()
    elif device.type == "cuda":
        torch.cuda.empty_cache()
    elif device.type == "xpu" and hasattr(torch, "xpu"):
        torch.xpu.empty_cache()


def _rows(
    picture: torch.Tensor, top: int, bottom: int, halo: int, device: torch.device
) -> tuple[torch.Tensor, int]:
    """Rows ``top``..``bottom`` of a CxHxW picture with ``halo`` more rows on each side where
    the picture has them, as 1xCxRxW on ``device``, and where row ``top`` is in it."""
    start = max(0, top - halo)
    stop = min(int(picture.shape[-2]), bottom + halo)
    part = picture[:, start:stop].to(device=device, dtype=torch.float32)[None].clamp(0, 1)
    return part, top - start


def noise_sigma(picture: torch.Tensor, device: torch.device, step: Step = _nothing) -> float:
    """Robust noise level of a CxHxW sRGB picture: the median absolute 3x3 Laplacian of its luma
    (every `NOISE_SAMPLE_STEP`-th value in reading order), scaled to a Gaussian's sigma."""
    height, width = int(picture.shape[-2]), int(picture.shape[-1])
    kernel = torch.tensor([[[[0.0, 1.0, 0.0], [1.0, -4.0, 1.0], [0.0, 1.0, 0.0]]]], device=device)
    samples: list[torch.Tensor] = []
    for top, bottom in strips(height):
        rows, offset = _rows(picture[:3], top, bottom, 1, device)
        luma = _luma(rows)
        pad_top = 1 if top == 0 else 0
        pad_bottom = 1 if bottom == height else 0
        luma = F.pad(luma, (1, 1, pad_top, pad_bottom), mode="replicate")
        laplacian = F.conv2d(luma, kernel)[:, :, offset - 1 + pad_top :][:, :, : bottom - top]
        flat = laplacian.abs().flatten()
        first = (-top * width) % NOISE_SAMPLE_STEP
        samples.append(flat[first::NOISE_SAMPLE_STEP].cpu())
        step()
    values = torch.cat(samples)
    if values.numel() == 0:
        return 0.0
    return float(torch.median(values)) / 0.6745 / math.sqrt(20.0)


def _guide_eps(sigma: float) -> float:
    return max((GUIDE_NOISE_MULTIPLE * sigma) ** 2, _GUIDE_EPS_FLOOR)


def _run_model(network: Callable[[torch.Tensor], torch.Tensor], picture: torch.Tensor):
    """The model on a 1x3xhxw picture, padded by mirroring to a multiple of `MODEL_MULTIPLE`."""
    height, width = int(picture.shape[-2]), int(picture.shape[-1])
    pad_bottom, pad_right = (-height) % MODEL_MULTIPLE, (-width) % MODEL_MULTIPLE
    model_input = picture.clamp(0, 1)
    if GAMMA != 1.0:
        model_input = model_input**GAMMA
    if pad_bottom or pad_right:
        mirror = height > pad_bottom and width > pad_right
        model_input = F.pad(
            model_input, (0, pad_right, 0, pad_bottom), mode="reflect" if mirror else "replicate"
        )
    parameter = next(iter(getattr(network, "parameters", lambda: iter(()))()), None)
    if parameter is not None and parameter.dtype != model_input.dtype:
        model_input = model_input.to(parameter.dtype)
    return network(model_input)[:, :, :height, :width].float()


def analyse(
    picture: torch.Tensor,
    network: Callable[[torch.Tensor], torch.Tensor],
    device: torch.device,
    pixels: int,
    step: Step = _nothing,
) -> Analysis:
    """Run the model once on the reduced photo (a CxHxW picture, 0..1) and fit the colour maps.

    ``step`` is called between the parts of the work (each strip of the noise estimate and of
    the smoothing, the model, the fit), so a caller can report progress and stop there.
    """
    height, width = int(picture.shape[-2]), int(picture.shape[-1])
    with torch.inference_mode():
        sigma = noise_sigma(picture, device, step)
        eps = _guide_eps(sigma)
        smoothed = torch.empty((1, 3, height, width), dtype=torch.float32)
        halo = 2 * GUIDE_RADIUS
        for top, bottom in strips(height):
            rows, offset = _rows(picture[:3], top, bottom, halo, device)
            guide = _self_guided(rows, GUIDE_RADIUS, eps)
            smoothed[:, :, top:bottom] = guide[:, :, offset : offset + bottom - top].cpu()
            step()
        size = analysis_size(height, width, pixels)
        guide_small = _shrink(smoothed, *size).to(device)
        del smoothed
        photo_small = _shrink(picture[None, :3].float().clamp(0, 1), *size).to(device)
        result_small = _run_model(network, photo_small)
        del photo_small
        step()
        colour = _colour_coefficients(guide_small, result_small, COLOUR_RADIUS, COLOUR_EPS)
        del guide_small, result_small
        step()
    return Analysis(height, width, pixels, sigma, colour)


def analyse_fitting(
    picture: torch.Tensor,
    network: Callable[[torch.Tensor], torch.Tensor],
    device: torch.device,
    pixels: int,
    step: Step = _nothing,
    retrying: Step = _nothing,
) -> Analysis:
    """`analyse` at ``pixels``, and once more at `SMALL_ANALYSIS_PIXELS` when the device or the
    system ran out of memory there (``retrying`` is called before the second try). A photo that
    the lighter size would not reduce further, or another error, ends with the error.

    The job and the preview patch both analyse through this, so they end at the same size."""
    from localsr.core.memory_errors import is_out_of_memory

    height, width = int(picture.shape[-2]), int(picture.shape[-1])
    lighter = min(pixels, SMALL_ANALYSIS_PIXELS)
    try:
        return analyse(picture, network, device, pixels, step)
    except Exception as error:
        smaller = analysis_size(height, width, lighter) != analysis_size(height, width, pixels)
        if not smaller or not is_out_of_memory(error):
            raise
    # Outside the handler, so the failed attempt's tensors are gone before the memory is freed.
    free_device_memory(device)
    retrying()
    return analyse(picture, network, device, lighter, step)


def _colour_window(
    picture: torch.Tensor,
    analysis: Analysis,
    rows: tuple[int, int],
    top: int,
    left: int,
    device: torch.device,
    *,
    colour_maps: torch.Tensor | None = None,
) -> torch.Tensor:
    """The colour result of ``rows`` of a CxRxC window of the photo whose first pixel is at
    (``top``, ``left``) of the whole photo; 1x3xrowsxC, 0..1."""
    from localsr.core.restore_kernels import colour_affine_apply

    halo = 2 * GUIDE_RADIUS
    part, offset = _rows(picture[:3], rows[0], rows[1], halo, device)
    guide = _self_guided(part, GUIDE_RADIUS, _guide_eps(analysis.sigma))
    guide = guide[:, :, offset : offset + rows[1] - rows[0]]
    width = int(picture.shape[-1])
    maps = _upsample(
        analysis.colour.to(device) if colour_maps is None else colour_maps,
        analysis.height,
        analysis.width,
        (top + rows[0], top + rows[1]),
        (left, left + width),
    )
    return colour_affine_apply(maps, guide)


def _gain_window(
    picture: torch.Tensor,
    analysis: Analysis,
    rows: tuple[int, int],
    top: int,
    left: int,
    device: torch.device,
    *,
    gain_maps: torch.Tensor | None = None,
) -> torch.Tensor:
    """The gain G at ``rows`` of the window (as `_colour_window`); 1x3xrowsxC."""
    assert analysis.gain is not None
    part, offset = _rows(picture[:3], rows[0], rows[1], GAIN_GUIDE_RADIUS, device)
    mean = _box(srgb_to_linear(part), GAIN_GUIDE_RADIUS)[:, :, offset : offset + rows[1] - rows[0]]
    guide = torch.log(_luma(mean) + _LOG_FLOOR)
    width = int(picture.shape[-1])
    maps = _upsample(
        analysis.gain.to(device) if gain_maps is None else gain_maps,
        analysis.height,
        analysis.width,
        (top + rows[0], top + rows[1]),
        (left, left + width),
    )
    return torch.exp(maps[:, :3] * guide + maps[:, 3:]).clamp(GAIN_MIN, GAIN_MAX)


def _with_strength(result: torch.Tensor, gain: torch.Tensor, strength: float) -> torch.Tensor:
    return linear_to_srgb(srgb_to_linear(result) * gain ** (strength - 1.0))


def _fit_gain(photo_small: torch.Tensor, result_small: torch.Tensor) -> torch.Tensor:
    """The gain map's coefficients from the quarter-size linear photo and result (1x3xhxw)."""
    log_gain = torch.log(_box(result_small, 1) + _LOG_FLOOR) - torch.log(
        _box(photo_small, 1) + _LOG_FLOOR
    )
    guide = torch.log(_luma(photo_small) + _LOG_FLOOR)
    weights, offsets = _grey_coefficients(guide, log_gain, GAIN_RADIUS, GAIN_EPS)
    return torch.cat((weights, offsets), 1)


def render(
    picture: torch.Tensor,
    analysis: Analysis,
    device: torch.device,
    *,
    strength: float = 1.0,
    step: Step = _nothing,
    on_region: RegionReport | None = None,
) -> tuple[torch.Tensor, Analysis]:
    """The whole photo at ``strength``: a new 3xHxW CPU picture, and the analysis with its gain
    map when the strength needed one.

    A strength below 1 takes a second pass: the first writes the colour result and collects the
    quarter-size pictures the gain map is fitted on, the second applies the gain to each strip.

    ``on_region`` shows the strips as they are rendered: "started" with the strip's box
    (0, top, width, bottom) and "completed" with a function that returns its finished rows
    (3 x rows x width, float 0..1). A strength below 1 finishes a strip in the second pass, so
    the first only outlines them. The result does not depend on it.
    """
    height, width = int(picture.shape[-2]), int(picture.shape[-1])
    if (height, width) != (analysis.height, analysis.width):
        raise ValueError("The low light analysis belongs to a picture of another size.")
    if strength <= 0.0:
        return picture[:3].to("cpu", torch.float32, copy=True), analysis
    output = torch.empty((3, height, width), dtype=torch.float32)
    grid = gain_grid(height, width)
    blend = strength < 1.0
    # The quarter-size reductions are made in two passes, across while the strips are made and
    # down once at the end, so no full-size linear copy is kept.
    across_photo = torch.empty((1, 3, height, grid[1])) if blend else None
    across_result = torch.empty((1, 3, height, grid[1])) if blend else None
    parts = strips(height)

    def outline(index: int) -> None:
        if on_region is not None:
            top, bottom = parts[index]
            on_region("started", (0, top, width, bottom), None, index, len(parts))

    def finished(index: int) -> None:
        if on_region is not None:
            top, bottom = parts[index]
            on_region(
                "completed",
                (0, top, width, bottom),
                lambda: output[:, top:bottom],
                index + 1,
                len(parts),
            )

    with torch.inference_mode():
        colour_dev = analysis.colour.to(device)
        for index, rows in enumerate(parts):
            outline(index)
            result = _colour_window(picture, analysis, rows, 0, 0, device, colour_maps=colour_dev)
            output[:, rows[0] : rows[1]] = result[0].cpu()
            if not blend:
                finished(index)
            if across_photo is not None and across_result is not None:
                photo, _ = _rows(picture[:3], rows[0], rows[1], 0, device)
                across_photo[:, :, rows[0] : rows[1]] = _shrink(
                    srgb_to_linear(photo), rows[1] - rows[0], grid[1]
                ).cpu()
                across_result[:, :, rows[0] : rows[1]] = _shrink(
                    srgb_to_linear(result), rows[1] - rows[0], grid[1]
                ).cpu()
            step()
        del colour_dev
        if across_photo is None or across_result is None:
            return output, analysis
        if analysis.gain is None:
            photo_small = _shrink(across_photo, *grid).to(device)
            result_small = _shrink(across_result, *grid).to(device)
            analysis = replace(analysis, gain=_fit_gain(photo_small, result_small))
        del across_photo, across_result
        step()
        assert analysis.gain is not None
        gain_dev = analysis.gain.to(device)
        for index, rows in enumerate(parts):
            outline(index)
            result = output[:, rows[0] : rows[1]].to(device)[None]
            gain = _gain_window(picture, analysis, rows, 0, 0, device, gain_maps=gain_dev)
            output[:, rows[0] : rows[1]] = _with_strength(result, gain, strength)[0].cpu()
            finished(index)
            step()
        del gain_dev
    return output, analysis


def with_gain(
    picture: torch.Tensor, analysis: Analysis, device: torch.device, step: Step = _nothing
) -> Analysis:
    """``analysis`` with its gain map, fitted on the whole photo as `render` fits it."""
    if analysis.gain is not None:
        return analysis
    height = analysis.height
    grid = gain_grid(analysis.height, analysis.width)
    across_photo = torch.empty((1, 3, height, grid[1]))
    across_result = torch.empty((1, 3, height, grid[1]))
    with torch.inference_mode():
        for rows in strips(height):
            result = _colour_window(picture, analysis, rows, 0, 0, device)
            photo, _ = _rows(picture[:3], rows[0], rows[1], 0, device)
            across_photo[:, :, rows[0] : rows[1]] = _shrink(
                srgb_to_linear(photo), rows[1] - rows[0], grid[1]
            ).cpu()
            across_result[:, :, rows[0] : rows[1]] = _shrink(
                srgb_to_linear(result), rows[1] - rows[0], grid[1]
            ).cpu()
            step()
        photo_small = _shrink(across_photo, *grid).to(device)
        result_small = _shrink(across_result, *grid).to(device)
        return replace(analysis, gain=_fit_gain(photo_small, result_small))


def render_window(
    window: torch.Tensor,
    analysis: Analysis,
    *,
    top: int,
    left: int,
    strength: float = 1.0,
    device: torch.device | None = None,
) -> torch.Tensor:
    """A part of the photo (CxRxC, its first pixel at ``top``, ``left`` of the whole photo)
    rendered with the whole photo's analysis, as `render` renders those pixels. Pixels within a
    few of the window's edges (where the photo goes on) differ slightly, because the smoothing
    there sees only the window. A strength below 1 needs the analysis's gain (`with_gain`)."""
    device = device or torch.device("cpu")
    if strength <= 0.0:
        return window[:3].to("cpu", torch.float32, copy=True)
    if strength < 1.0 and analysis.gain is None:
        raise ValueError("A strength below 1 needs the analysis's gain map.")
    rows_count, width = int(window.shape[-2]), int(window.shape[-1])
    output = torch.empty((3, rows_count, width), dtype=torch.float32)
    with torch.inference_mode():
        for rows in strips(rows_count):
            result = _colour_window(window, analysis, rows, top, left, device)
            if strength < 1.0:
                gain = _gain_window(window, analysis, rows, top, left, device)
                result = _with_strength(result, gain, strength)
            output[:, rows[0] : rows[1]] = result[0].cpu()
    return output


def piece_count(height: int, strength: float) -> int:
    """How often `analyse` and `render` call ``step`` for a photo ``height`` rows high."""
    count = len(strips(height))
    analysis = 2 * count + 2
    rendering = count if strength >= 1.0 else 2 * count + 1
    return analysis + rendering
