"""Timing comparisons, output quality (reference + ground-truth), and CUPTI trace aggregation."""

from __future__ import annotations

import hashlib
import json
import math
import statistics
from functools import lru_cache
from pathlib import Path

# Two-sided Student t critical values at 95%. For larger degrees of freedom
# take the next smaller tabulated value, which widens the interval.
_T95 = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
    10: 2.228,
    11: 2.201,
    12: 2.179,
    13: 2.160,
    14: 2.145,
    15: 2.131,
    16: 2.120,
    17: 2.110,
    18: 2.101,
    19: 2.093,
    20: 2.086,
    25: 2.060,
    30: 2.042,
    40: 2.021,
    60: 2.000,
    120: 1.980,
}


def time_reduction(baseline: list[float], variant: list[float]) -> dict:
    """Approximate Welch interval on log times, reported as relative reduction.

    Each fixed-count repeat block uses its own process. The comparison assumes
    stable operating conditions and independent repeats. An anchor block
    rechecks the baseline after the sweep so clock drift is visible.
    """
    a, b = [math.log(x) for x in baseline], [math.log(x) for x in variant]
    delta = statistics.mean(b) - statistics.mean(a)
    va, vb = statistics.variance(a) / len(a), statistics.variance(b) / len(b)
    variance = va + vb
    if variance == 0:
        return {"estimate_pct": -100 * math.expm1(delta), "ci95_pct": None}
    degrees = variance**2 / (va**2 / (len(a) - 1) + vb**2 / (len(b) - 1))
    critical = _T95[max(d for d in _T95 if d <= max(1, degrees))]
    width = critical * math.sqrt(variance)
    return {
        "estimate_pct": -100 * math.expm1(delta),
        "ci95_pct": [-100 * math.expm1(delta + width), -100 * math.expm1(delta - width)],
    }


def quality(output, reference=None):
    import numpy as np

    values = [output] if isinstance(output, np.ndarray) else list(output)
    if not values or any(array.size == 0 for array in values):
        raise ValueError("An engine returned no pixels or probe values")
    digest = hashlib.sha256()
    sse = peak = 0.0
    count, finite = 0, True
    same_shapes = reference is None or (
        len(reference) == len(values)
        and all(
            output.shape == original.shape
            for output, original in zip(values, reference, strict=True)
        )
    )
    for index, item in enumerate(values):
        array = np.ascontiguousarray(item)
        digest.update(f"{array.dtype}:{array.shape}:".encode())
        digest.update(memoryview(array).cast("B"))
        finite &= bool(np.isfinite(array).all())
        if reference is not None and same_shapes and finite:
            original = reference[index]
            data_range = (
                float(np.iinfo(original.dtype).max)
                if original.dtype.kind == "u"
                else max(1.0, float(np.max(np.abs(original))))
            )
            difference = (array.astype(np.float64) - original) / data_range
            sse += float(np.vdot(difference.ravel(), difference.ravel()))
            peak = max(peak, float(np.abs(difference).max()))
            count += array.size
    return {
        "output_sha256": digest.hexdigest(),
        "finite": finite,
        "shape_matches_baseline": same_shapes,
        "psnr_db": ("inf" if not sse else -10.0 * math.log10(sse / count))
        if count and finite
        else None,
        "normalized_max_abs_error": peak if count and finite else None,
    }, values


def _to_nchw_float01(arrays):
    """Normalize image/video arrays (HWC uint8, CHW uint8/float, NCHW float) to (N, C, H, W) float32 in [0, 1]."""
    import numpy as np
    import torch

    items = [arrays] if isinstance(arrays, np.ndarray) else list(arrays)
    tensors = []
    for item in items:
        arr = np.asarray(item)
        if arr.ndim == 4 and arr.shape[0] == 1:
            arr = arr[0]
        if arr.ndim == 2:
            arr = arr[None, :, :]
        elif arr.ndim == 3 and arr.shape[-1] in (1, 3, 4) and arr.shape[0] not in (1, 3, 4):
            arr = np.transpose(arr, (2, 0, 1))
        elif arr.ndim == 3 and arr.shape[-1] == 3 and arr.shape[0] != 3:
            arr = np.transpose(arr, (2, 0, 1))
        if arr.dtype.kind == "u":
            scale = float(np.iinfo(arr.dtype).max)
            t = torch.from_numpy(np.ascontiguousarray(arr)).float().div_(scale)
        else:
            t = torch.from_numpy(np.ascontiguousarray(arr)).float()
        if t.ndim == 3:
            t = t.unsqueeze(0)
        tensors.append(t)
    return torch.cat(tensors, dim=0)


def compute_ssim(pred, target) -> float:
    """Windowed SSIM (Wang et al. 2004) in [0, 1] on (N, C, H, W) float32 tensors in [0, 1]."""
    import torch.nn.functional as F

    win = min(11, int(pred.shape[-2]), int(pred.shape[-1]))
    if win % 2 == 0:
        win = max(1, win - 1)
    mu_x = F.avg_pool2d(pred, kernel_size=win, stride=1)
    mu_y = F.avg_pool2d(target, kernel_size=win, stride=1)
    sigma_x = F.avg_pool2d(pred * pred, kernel_size=win, stride=1) - mu_x * mu_x
    sigma_y = F.avg_pool2d(target * target, kernel_size=win, stride=1) - mu_y * mu_y
    sigma_xy = F.avg_pool2d(pred * target, kernel_size=win, stride=1) - mu_x * mu_y
    c1 = 0.01**2
    c2 = 0.03**2
    ssim_map = ((2.0 * mu_x * mu_y + c1) * (2.0 * sigma_xy + c2)) / (
        (mu_x * mu_x + mu_y * mu_y + c1) * (sigma_x.clamp_min(0.0) + sigma_y.clamp_min(0.0) + c2)
    )
    return float(ssim_map.mean().item())


@lru_cache(maxsize=1)
def _optional_lpips_model():
    try:
        import lpips  # type: ignore[import-not-found]
    except ImportError:
        return None
    try:
        return lpips.LPIPS(net="alex").eval()
    except Exception:  # noqa: BLE001
        return None


def ground_truth_quality(output, ground_truth) -> dict:
    """Score output pixels against real high-res ground truth (PSNR, SSIM, optional LPIPS)."""
    import torch
    import torch.nn.functional as F

    if ground_truth is None:
        return {"gt_psnr_db": None, "gt_ssim": None, "gt_lpips": None}
    pred = _to_nchw_float01(output)
    target = _to_nchw_float01(ground_truth)
    if pred.shape[0] != target.shape[0] or pred.shape[1] != target.shape[1]:
        return {"gt_psnr_db": None, "gt_ssim": None, "gt_lpips": None}
    if not bool(torch.isfinite(pred).all()):
        return {"gt_psnr_db": None, "gt_ssim": None, "gt_lpips": None}
    if pred.shape[-2:] != target.shape[-2:]:
        target = F.interpolate(
            target, size=pred.shape[-2:], mode="bicubic", align_corners=False
        ).clamp(0.0, 1.0)
    pred = pred.clamp(0.0, 1.0)
    target = target.clamp(0.0, 1.0)
    mse = float(torch.mean((pred.double() - target.double()) ** 2).item())
    gt_psnr = "inf" if mse == 0.0 else -10.0 * math.log10(mse)
    gt_ssim = compute_ssim(pred, target)
    gt_lpips = None
    lpips_fn = _optional_lpips_model()
    if lpips_fn is not None and pred.shape[1] == 3 and min(pred.shape[-2:]) >= 32:
        try:
            with torch.inference_mode():
                score = lpips_fn(pred * 2.0 - 1.0, target * 2.0 - 1.0)
            gt_lpips = float(score.mean().item())
        except Exception:  # noqa: BLE001
            gt_lpips = None
    return {"gt_psnr_db": gt_psnr, "gt_ssim": gt_ssim, "gt_lpips": gt_lpips}


def load_reference(path: Path):
    import numpy as np

    with np.load(path, allow_pickle=False) as result:
        return [result[name] for name in result.files]


def summarize_trace(path: Path) -> dict:
    events = json.loads(path.read_text(encoding="utf-8"))["traceEvents"]
    stages = sorted(
        (event["ts"], event["ts"] + event["dur"], event["name"].removeprefix("stage/"))
        for event in events
        if event.get("cat") == "user_annotation" and event["name"].startswith("stage/")
    )
    totals = _counters()
    per_stage: dict[str, dict] = {}
    runtime = {
        event.get("args", {}).get("correlation"): event["ts"]
        for event in events
        if event.get("cat") in {"cuda_runtime", "cuda_driver"}
        and "correlation" in event.get("args", {})
    }
    for event in events:
        cat, name = event.get("cat"), event.get("name", "")
        if cat not in {"kernel", "gpu_memcpy", "gpu_memset", "cuda_runtime", "cuda_driver"}:
            continue
        args = event.get("args", {})
        ts = runtime.get(args.get("correlation"), event.get("ts", -1))
        stage = next((name for start, end, name in stages if start <= ts < end), "unattributed")
        counts = per_stage.setdefault(stage, _counters())
        for result in (totals, counts):
            if cat == "kernel":
                result["gpu_kernels"] += 1
                result["gpu_kernel_us_sum"] += event.get("dur", 0)
            elif cat == "gpu_memcpy":
                result["gpu_memcpy_bytes"] += args.get("bytes", args.get("Bytes", 0))
            elif name.startswith(("cudaLaunch", "cuLaunch", "cudaGraphLaunch", "cuGraphLaunch")):
                result["host_launch_calls"] += 1
            elif "Synchronize" in name or (
                "Memcpy" in name and "Async" not in name and "Get" not in name
            ):
                result["host_sync_calls"] += 1
            elif name in {"cudaFree", "cuMemFree", "cuMemFree_v2"}:
                result["driver_free_calls"] += 1
    return {"totals": totals, "stages": per_stage}


def _counters() -> dict:
    return {
        "gpu_kernels": 0,
        "gpu_kernel_us_sum": 0.0,
        "gpu_memcpy_bytes": 0,
        "host_launch_calls": 0,
        "host_sync_calls": 0,
        "driver_free_calls": 0,
    }
