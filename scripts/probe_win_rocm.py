#!/usr/bin/env python3
"""Read-only hardware & engine probe for PyTorch-on-ROCm on Windows (and Linux ROCm).

Installs nothing and downloads nothing. Given an already-installed ROCm PyTorch
environment, emits structured JSONL records covering:
  1. environment (Python, PyTorch/HIP, ONNX Runtime providers, ROCm env vars)
  2. devices (gcnArchName, release-readiness classification, fallback decisions)
  3. dtype_support (fp32 / fp16 / bf16 finite checks)
  4. sdpa_backends (FLASH_ATTENTION, EFFICIENT_ATTENTION, MATH, auto)
  5. microbench (conv2d and matmul timings + GFLOP/s across dtypes)
  6. photo_sr (real LocalSR SPAN and PULSE with random weights, PyTorch vs DirectML ONNX)
  7. diffusion_sr (real LocalSR KandinskyImageSRBakedTransformer at small size, random weights)
  8. summary
"""

from __future__ import annotations

import argparse
import io
import json
import math
import os
import platform
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import numpy as np  # noqa: E402
import torch  # noqa: E402
import torch.nn.functional as F  # noqa: E402

import localsr  # noqa: E402
from localsr.core.onnx_runtime import prepare_export_model  # noqa: E402
from localsr.core.rocm_env import (  # noqa: E402
    MIOPEN_FIND_MODE_ENV,
    MIOPEN_GEMM_ENV,
    ROCM_AOTRITON_ENV,
    rocm_sdpa_kernel_name,
)
from localsr.core.win_rocm import (  # noqa: E402
    WIN_ROCM_BLOCKED_ARCHES,
    WIN_ROCM_ENABLE_ENV,
    WIN_ROCM_RELEASE_READY_ARCHES,
    detect_win_rocm_devices,
    resolve_win_amd_backend,
    win_rocm_enabled,
)
from localsr.image_models.kandinsky_sr.transformer import (  # noqa: E402
    KandinskyImageSRBakedTransformer,
    TransformerConfig,
)
from localsr.image_models.pulse.arch import PULSE  # noqa: E402


def _now_utc() -> str:
    return datetime.now(UTC).isoformat()


def _sync(device: torch.device) -> None:
    if device.type == "cuda":
        torch.cuda.synchronize(device)


def _time_ms(
    device: torch.device, fn: Callable[[], Any], warmup: int, iters: int
) -> tuple[float, float, Any]:
    out = None
    for _ in range(max(0, warmup)):
        out = fn()
        _sync(device)
    samples: list[float] = []
    for _ in range(max(1, iters)):
        _sync(device)
        t0 = time.perf_counter()
        out = fn()
        _sync(device)
        samples.append((time.perf_counter() - t0) * 1000.0)
    return float(statistics.median(samples)), float(min(samples)), out


def _psnr_db(ref: np.ndarray, test: np.ndarray) -> float | None:
    if ref.shape != test.shape:
        return None
    if not (np.isfinite(ref).all() and np.isfinite(test).all()):
        return None
    mse = float(np.mean((ref.astype(np.float64) - test.astype(np.float64)) ** 2))
    if mse <= 0.0:
        return 120.0
    return float(10.0 * math.log10(1.0 / mse))


def _ort_info() -> tuple[str | None, list[str]]:
    try:
        import onnxruntime as ort

        ort.disable_telemetry_events()
        return str(getattr(ort, "__version__", "")), list(ort.get_available_providers())
    except (ImportError, OSError, RuntimeError):
        return None, []


def _probe_dtype_support(device: torch.device) -> dict[str, Any]:
    bf16_reported: bool | None = None
    if device.type == "cuda":
        try:
            bf16_reported = bool(torch.cuda.is_bf16_supported(including_emulation=False))
        except TypeError:
            bf16_reported = bool(torch.cuda.is_bf16_supported())
        except RuntimeError:
            bf16_reported = False

    results: dict[str, dict[str, Any]] = {}
    for name, dtype in (("fp32", torch.float32), ("fp16", torch.float16), ("bf16", torch.bfloat16)):
        try:
            with torch.inference_mode():
                a = torch.randn((64, 64), device=device, dtype=dtype)
                b = torch.randn((64, 64), device=device, dtype=dtype)
                mm = a @ b
                x = torch.randn((1, 8, 32, 32), device=device, dtype=dtype)
                w = torch.randn((8, 8, 3, 3), device=device, dtype=dtype)
                cv = F.conv2d(x, w, padding=1)
                _sync(device)
                finite = bool(torch.isfinite(mm).all().item() and torch.isfinite(cv).all().item())
            results[name] = {"supported": True, "finite": finite, "error": None}
        except (RuntimeError, NotImplementedError, TypeError) as exc:
            results[name] = {"supported": False, "finite": False, "error": str(exc)}
    return {
        "device": str(device),
        "cuda_bf16_no_emulation": bf16_reported,
        "dtypes": results,
    }


def _probe_sdpa_backends(device: torch.device, warmup: int, iters: int) -> dict[str, Any]:
    from torch.nn.attention import SDPBackend, sdpa_kernel

    kernel_label = rocm_sdpa_kernel_name(device.type, device.index, torch_module=torch)
    trials: list[dict[str, Any]] = []
    dtypes = [("fp16", torch.float16), ("bf16", torch.bfloat16), ("fp32", torch.float32)]
    backends: list[tuple[str, Any]] = [
        ("auto", None),
        ("flash", SDPBackend.FLASH_ATTENTION),
        ("efficient", SDPBackend.EFFICIENT_ATTENTION),
        ("math", SDPBackend.MATH),
    ]
    for dtype_name, dtype in dtypes:
        if device.type == "cpu" and dtype == torch.float16:
            continue
        try:
            q = torch.randn((1, 8, 256, 64), device=device, dtype=dtype)
            k = torch.randn((1, 8, 256, 64), device=device, dtype=dtype)
            v = torch.randn((1, 8, 256, 64), device=device, dtype=dtype)
        except (RuntimeError, TypeError) as exc:
            trials.append({"dtype": dtype_name, "backend": "alloc", "ok": False, "error": str(exc)})
            continue
        for bname, backend in backends:
            if backend is not None and device.type == "cpu" and bname != "math":
                continue
            try:

                def _run(
                    q_t: torch.Tensor = q,
                    k_t: torch.Tensor = k,
                    v_t: torch.Tensor = v,
                    be: Any = backend,
                ) -> torch.Tensor:
                    with torch.inference_mode():
                        if be is None:
                            return F.scaled_dot_product_attention(q_t, k_t, v_t)
                        with sdpa_kernel(be):
                            return F.scaled_dot_product_attention(q_t, k_t, v_t)

                med_ms, min_ms, out = _time_ms(device, _run, warmup, iters)
                finite = bool(torch.isfinite(out).all().item())
                trials.append(
                    {
                        "dtype": dtype_name,
                        "backend": bname,
                        "ok": True,
                        "finite": finite,
                        "median_ms": round(med_ms, 3),
                        "min_ms": round(min_ms, 3),
                        "error": None,
                    }
                )
            except (RuntimeError, NotImplementedError, TypeError) as exc:
                trials.append(
                    {
                        "dtype": dtype_name,
                        "backend": bname,
                        "ok": False,
                        "finite": False,
                        "median_ms": None,
                        "min_ms": None,
                        "error": str(exc),
                    }
                )
    return {
        "device": str(device),
        "rocm_sdpa_kernel_name": kernel_label,
        "trials": trials,
    }


def _probe_microbench(
    device: torch.device,
    *,
    matmul_n: int,
    conv_hw: int,
    warmup: int,
    iters: int,
) -> dict[str, Any]:
    mm_ops = 2.0 * (matmul_n**3)
    conv_c = 64
    conv_ops = 2.0 * conv_c * conv_c * 9 * conv_hw * conv_hw
    torch.manual_seed(0)
    a32 = torch.randn((matmul_n, matmul_n), device=device, dtype=torch.float32)
    b32 = torch.randn((matmul_n, matmul_n), device=device, dtype=torch.float32)
    x32 = torch.randn((1, conv_c, conv_hw, conv_hw), device=device, dtype=torch.float32)
    w32 = torch.randn((conv_c, conv_c, 3, 3), device=device, dtype=torch.float32) * 0.02

    mm_ref: torch.Tensor | None = None
    cv_ref: torch.Tensor | None = None
    rows: list[dict[str, Any]] = []

    for dtype_name, dtype in (
        ("fp32", torch.float32),
        ("fp16", torch.float16),
        ("bf16", torch.bfloat16),
    ):
        if device.type == "cpu" and dtype == torch.float16:
            continue
        try:
            a = a32.to(dtype)
            b = b32.to(dtype)
            x = x32.to(dtype)
            w = w32.to(dtype)
            with torch.inference_mode():
                mm_med, mm_min, mm_out = _time_ms(
                    device, lambda lhs=a, rhs=b: lhs @ rhs, warmup, iters
                )
                cv_med, cv_min, cv_out = _time_ms(
                    device, lambda inp=x, wt=w: F.conv2d(inp, wt, padding=1), warmup, iters
                )
            if dtype == torch.float32:
                mm_ref = mm_out.float()
                cv_ref = cv_out.float()
            mm_diff = (
                float((mm_out.float() - mm_ref).abs().max().item()) if mm_ref is not None else None
            )
            cv_diff = (
                float((cv_out.float() - cv_ref).abs().max().item()) if cv_ref is not None else None
            )
            rows.append(
                {
                    "dtype": dtype_name,
                    "ok": True,
                    "matmul_n": matmul_n,
                    "matmul_median_ms": round(mm_med, 3),
                    "matmul_min_ms": round(mm_min, 3),
                    "matmul_gflops": round((mm_ops / (mm_med / 1000.0)) / 1e9, 2)
                    if mm_med > 0
                    else None,
                    "matmul_max_abs_diff": round(mm_diff, 5) if mm_diff is not None else None,
                    "conv_shape": [1, conv_c, conv_hw, conv_hw],
                    "conv_median_ms": round(cv_med, 3),
                    "conv_min_ms": round(cv_min, 3),
                    "conv_gflops": round((conv_ops / (cv_med / 1000.0)) / 1e9, 2)
                    if cv_med > 0
                    else None,
                    "conv_max_abs_diff": round(cv_diff, 5) if cv_diff is not None else None,
                    "finite": bool(
                        torch.isfinite(mm_out).all().item() and torch.isfinite(cv_out).all().item()
                    ),
                }
            )
        except (RuntimeError, NotImplementedError, TypeError) as exc:
            rows.append({"dtype": dtype_name, "ok": False, "error": str(exc)})
    return {"device": str(device), "results": rows}


def _export_onnx_bytes(model: torch.nn.Module, arch: str, sample: torch.Tensor) -> bytes:
    import copy

    export_mod = copy.deepcopy(model).cpu().float().eval()
    prepare_export_model(export_mod, arch)
    buf = io.BytesIO()
    with torch.inference_mode(False), torch.no_grad():
        torch.onnx.export(
            export_mod,
            (sample.detach().cpu().float(),),
            buf,
            input_names=["image"],
            output_names=["restored"],
            opset_version=20,
            dynamo=False,
            external_data=False,
        )
    return buf.getvalue()


def _run_ort_provider(
    graph: bytes,
    provider: str,
    inp_np: np.ndarray,
    warmup: int,
    iters: int,
) -> tuple[float | None, float | None, np.ndarray | None, str | None]:
    try:
        import onnxruntime as ort

        ort.disable_telemetry_events()
        if provider not in ort.get_available_providers():
            return None, None, None, f"{provider} not available"
        opts = ort.SessionOptions()
        opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        sess = ort.InferenceSession(graph, sess_options=opts, providers=[provider])
        in_name = sess.get_inputs()[0].name
        for _ in range(max(0, warmup)):
            out = sess.run(None, {in_name: inp_np})[0]
        times: list[float] = []
        out = None
        for _ in range(max(1, iters)):
            t0 = time.perf_counter()
            out = sess.run(None, {in_name: inp_np})[0]
            times.append((time.perf_counter() - t0) * 1000.0)
        return float(statistics.median(times)), float(min(times)), out, None
    except Exception as exc:  # noqa: BLE001 - hardware EP probe must report failures in JSONL
        return None, None, None, str(exc)


def _probe_photo_sr(
    model_name: str,
    model: torch.nn.Module,
    *,
    device: torch.device,
    tile_size: int,
    warmup: int,
    iters: int,
    compare_ort_cpu: bool,
) -> dict[str, Any]:
    torch.manual_seed(0)
    inp_cpu = torch.rand((1, 3, tile_size, tile_size), dtype=torch.float32)
    inp_np = inp_cpu.numpy()

    model_fp32 = model.to(device=device, dtype=torch.float32).eval()
    inp_dev = inp_cpu.to(device=device, dtype=torch.float32)
    with torch.inference_mode():
        fp32_med, fp32_min, fp32_out = _time_ms(device, lambda: model_fp32(inp_dev), warmup, iters)
    fp32_np = fp32_out.detach().cpu().float().numpy()

    fp16_med: float | None = None
    fp16_psnr: float | None = None
    fp16_error: str | None = None
    if device.type == "cuda":
        try:
            model_fp16 = model.to(device=device, dtype=torch.float16).eval()
            inp_16 = inp_cpu.to(device=device, dtype=torch.float16)
            with torch.inference_mode():
                fp16_med, _fp16_min, fp16_out = _time_ms(
                    device, lambda: model_fp16(inp_16), warmup, iters
                )
            fp16_psnr = _psnr_db(fp32_np, fp16_out.detach().cpu().float().numpy())
            model.to(device="cpu", dtype=torch.float32)
        except (RuntimeError, TypeError) as exc:
            fp16_error = str(exc)

    dml_med: float | None = None
    dml_psnr: float | None = None
    dml_status = "skipped"
    ort_cpu_med: float | None = None
    ort_cpu_psnr: float | None = None
    ort_ver, ort_providers = _ort_info()
    need_onnx = "DmlExecutionProvider" in ort_providers or (
        compare_ort_cpu and "CPUExecutionProvider" in ort_providers
    )
    if need_onnx:
        try:
            graph = _export_onnx_bytes(model, model_name, inp_cpu)
        except Exception as exc:  # noqa: BLE001
            dml_status = f"onnx_export_failed: {exc}"
            graph = b""
        if graph and "DmlExecutionProvider" in ort_providers:
            dml_med, _dml_min, dml_out, dml_err = _run_ort_provider(
                graph, "DmlExecutionProvider", inp_np, warmup, iters
            )
            if dml_err is None and dml_out is not None:
                dml_status = "ok"
                dml_psnr = _psnr_db(fp32_np, dml_out)
            else:
                dml_status = f"error: {dml_err}"
        elif "DmlExecutionProvider" not in ort_providers:
            dml_status = "unavailable"
        if graph and compare_ort_cpu and "CPUExecutionProvider" in ort_providers:
            ort_cpu_med, _cmin, ort_cpu_out, _cerr = _run_ort_provider(
                graph, "CPUExecutionProvider", inp_np, warmup, iters
            )
            if ort_cpu_out is not None:
                ort_cpu_psnr = _psnr_db(fp32_np, ort_cpu_out)
    else:
        dml_status = "unavailable" if ort_ver is not None else "onnxruntime_not_installed"

    return {
        "model": model_name,
        "device": str(device),
        "tile_size": tile_size,
        "output_shape": list(fp32_np.shape),
        "finite": bool(np.isfinite(fp32_np).all()),
        "torch_fp32_median_ms": round(fp32_med, 3),
        "torch_fp32_min_ms": round(fp32_min, 3),
        "torch_fp16_median_ms": round(fp16_med, 3) if fp16_med is not None else None,
        "psnr_fp16_vs_fp32_db": round(fp16_psnr, 2) if fp16_psnr is not None else None,
        "fp16_error": fp16_error,
        "dml_status": dml_status,
        "dml_median_ms": round(dml_med, 3) if dml_med is not None else None,
        "psnr_dml_vs_fp32_db": round(dml_psnr, 2) if dml_psnr is not None else None,
        "speedup_torch_fp32_vs_dml": (
            round(dml_med / fp32_med, 3) if dml_med and fp32_med > 0 else None
        ),
        "speedup_torch_fp16_vs_dml": (
            round(dml_med / fp16_med, 3) if dml_med and fp16_med and fp16_med > 0 else None
        ),
        "ort_cpu_median_ms": round(ort_cpu_med, 3) if ort_cpu_med is not None else None,
        "psnr_ort_cpu_vs_fp32_db": round(ort_cpu_psnr, 2) if ort_cpu_psnr is not None else None,
    }


def _probe_diffusion_sr(
    *,
    device: torch.device,
    latent_size: int,
    num_blocks: int,
    model_dim: int,
    warmup: int,
    iters: int,
) -> dict[str, Any]:
    torch.manual_seed(0)
    head_dim = 64 if model_dim >= 64 else model_dim
    axes = (
        head_dim // 4,
        (head_dim - head_dim // 4) // 2,
        head_dim - head_dim // 4 - (head_dim - head_dim // 4) // 2,
    )
    cfg = TransformerConfig(
        in_visual_dim=16,
        out_visual_dim=16,
        time_dim=model_dim,
        patch_size=(1, 2, 2),
        model_dim=model_dim,
        ff_dim=model_dim * 2,
        num_visual_blocks=num_blocks,
        axes_dims=axes,
        baked_timesteps=(0.244,),
        baked_latent_size=latent_size,
    )
    dit = KandinskyImageSRBakedTransformer(cfg).eval()
    hidden = torch.randn((1, 1, latent_size, latent_size, 16), dtype=torch.float32)
    t_idx = torch.tensor([0], dtype=torch.long)

    dtype_runs: dict[str, dict[str, Any]] = {}
    target_dtypes: list[tuple[str, torch.dtype]] = [("fp32", torch.float32)]
    if device.type == "cuda":
        target_dtypes.extend([("bf16", torch.bfloat16), ("fp16", torch.float16)])
    overall_finite = True

    for dname, dtype in target_dtypes:
        try:
            dit.to(device=device, dtype=dtype)
            # Keep baked modulation / time tables in fp32 as Kandinsky ImageSR does in production.
            dit.time_embed_table = dit.time_embed_table.to(device=device, dtype=torch.float32)
            h_in = hidden.to(device=device, dtype=dtype)
            t_in = t_idx.to(device=device)
            with torch.inference_mode():
                med_ms, min_ms, out = _time_ms(
                    device, lambda h=h_in, t=t_in: dit(h, t), warmup, iters
                )
            finite = bool(torch.isfinite(out).all().item())
            overall_finite = overall_finite and finite
            dtype_runs[dname] = {
                "ok": True,
                "finite": finite,
                "median_ms": round(med_ms, 3),
                "min_ms": round(min_ms, 3),
                "output_shape": list(out.shape),
                "error": None,
            }
        except (RuntimeError, NotImplementedError, TypeError) as exc:
            dtype_runs[dname] = {"ok": False, "finite": False, "error": str(exc)}

    return {
        "model": "KandinskyImageSRBakedTransformer",
        "device": str(device),
        "config": {
            "latent_size": latent_size,
            "num_visual_blocks": num_blocks,
            "model_dim": model_dim,
        },
        "dml_supported": False,
        "dml_note": "DirectML/ONNX has no Kandinsky ImageSR PyTorch diffusion path",
        "finite": overall_finite,
        "runs": dtype_runs,
    }


def _emit(record: dict[str, Any], stream: Any) -> None:
    payload = {"timestamp_utc": _now_utc(), **record}
    line = json.dumps(payload, sort_keys=True)
    print(line, flush=True)
    if stream is not None:
        stream.write(line + "\n")
        stream.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device-index", type=int, default=0)
    parser.add_argument("--tile-size", type=int, default=128)
    parser.add_argument("--matmul-n", type=int, default=1024)
    parser.add_argument("--conv-hw", type=int, default=128)
    parser.add_argument("--dit-latent-size", type=int, default=32)
    parser.add_argument("--dit-blocks", type=int, default=4)
    parser.add_argument("--dit-dim", type=int, default=256)
    parser.add_argument("--warmup", type=int, default=2)
    parser.add_argument("--iters", type=int, default=5)
    parser.add_argument("--allow-cpu-fallback", action="store_true")
    parser.add_argument("--compare-ort-cpu", action="store_true")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    out_stream = None
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        out_stream = args.output.open("w", encoding="utf-8")

    try:
        ort_ver, ort_providers = _ort_info()
        dml_present = "DmlExecutionProvider" in ort_providers
        _emit(
            {
                "event": "environment",
                "platform": sys.platform,
                "os_release": platform.platform(),
                "python": sys.version.split()[0],
                "localsr_file": str(Path(localsr.__file__).resolve()),
                "torch_version": torch.__version__,
                "torch_hip": getattr(torch.version, "hip", None),
                "torch_cuda": getattr(torch.version, "cuda", None),
                "cuda_is_available": bool(torch.cuda.is_available()),
                "onnxruntime_version": ort_ver,
                "onnxruntime_providers": ort_providers,
                "win_rocm_env_enabled": win_rocm_enabled(),
                "env": {
                    WIN_ROCM_ENABLE_ENV: os.environ.get(WIN_ROCM_ENABLE_ENV),
                    MIOPEN_FIND_MODE_ENV: os.environ.get(MIOPEN_FIND_MODE_ENV),
                    MIOPEN_GEMM_ENV: os.environ.get(MIOPEN_GEMM_ENV),
                    ROCM_AOTRITON_ENV: os.environ.get(ROCM_AOTRITON_ENV),
                },
                "release_ready_arches_count": len(WIN_ROCM_RELEASE_READY_ARCHES),
                "blocked_arches_count": len(WIN_ROCM_BLOCKED_ARCHES),
            },
            out_stream,
        )

        rocm_devices = detect_win_rocm_devices(
            allow_when_disabled=True,
            allow_non_windows=True,
            torch_module=torch,
        )
        dxgi: list[dict[str, Any]] = []
        if sys.platform == "win32":
            try:
                from localsr.core.windows_adapters import directml_adapters

                dxgi = directml_adapters(probe=False)
            except (ImportError, OSError, RuntimeError):
                dxgi = []

        decisions = {
            kind: asdict(
                resolve_win_amd_backend(
                    model_kind=kind,
                    rocm_devices=rocm_devices,
                    directml_available=dml_present,
                    allow_when_disabled=True,
                )
            )
            for kind in ("spandrel_image", "kandinsky_sr", "seedvr2")
        }
        _emit(
            {
                "event": "devices",
                "rocm_devices": [asdict(d) for d in rocm_devices],
                "dxgi_adapters": dxgi,
                "dispatch_preview": decisions,
            },
            out_stream,
        )

        if rocm_devices and 0 <= args.device_index < len(rocm_devices):
            active_device = torch.device(f"cuda:{args.device_index}")
            active_arch = rocm_devices[args.device_index].arch
            active_aotriton_supported = rocm_devices[args.device_index].status.aotriton_supported
        elif args.allow_cpu_fallback:
            active_device = torch.device("cpu")
            active_arch = None
            active_aotriton_supported = False
        else:
            _emit(
                {
                    "event": "summary",
                    "status": "no_rocm_device",
                    "message": (
                        "No ROCm/HIP GPU found via torch.version.hip + torch.cuda.is_available(). "
                        "Install TheRock ROCm PyTorch wheels or pass --allow-cpu-fallback for a dry run."
                    ),
                },
                out_stream,
            )
            return 2

        _emit({"event": "dtype_support", **_probe_dtype_support(active_device)}, out_stream)
        _emit(
            {
                "event": "sdpa_backends",
                **_probe_sdpa_backends(active_device, args.warmup, args.iters),
            },
            out_stream,
        )
        _emit(
            {
                "event": "microbench",
                **_probe_microbench(
                    active_device,
                    matmul_n=args.matmul_n
                    if active_device.type == "cuda"
                    else min(args.matmul_n, 256),
                    conv_hw=args.conv_hw if active_device.type == "cuda" else min(args.conv_hw, 64),
                    warmup=args.warmup,
                    iters=args.iters,
                ),
            },
            out_stream,
        )

        from spandrel.architectures.SPAN import SPAN

        torch.manual_seed(0)
        span_model = SPAN(num_in_ch=3, num_out_ch=3, feature_channels=48, upscale=4)
        _emit(
            {
                "event": "photo_sr",
                **_probe_photo_sr(
                    "SPAN",
                    span_model,
                    device=active_device,
                    tile_size=args.tile_size,
                    warmup=args.warmup,
                    iters=args.iters,
                    compare_ort_cpu=args.compare_ort_cpu,
                ),
            },
            out_stream,
        )

        torch.manual_seed(0)
        pulse_model = PULSE(dim=64, scale=4, n_blocks=8)
        _emit(
            {
                "event": "photo_sr",
                **_probe_photo_sr(
                    "PULSE",
                    pulse_model,
                    device=active_device,
                    tile_size=args.tile_size,
                    warmup=args.warmup,
                    iters=args.iters,
                    compare_ort_cpu=args.compare_ort_cpu,
                ),
            },
            out_stream,
        )

        _emit(
            {
                "event": "diffusion_sr",
                **_probe_diffusion_sr(
                    device=active_device,
                    latent_size=args.dit_latent_size,
                    num_blocks=args.dit_blocks,
                    model_dim=args.dit_dim,
                    warmup=args.warmup,
                    iters=args.iters,
                ),
            },
            out_stream,
        )

        sr_decision = resolve_win_amd_backend(
            model_kind="spandrel_image",
            rocm_devices=rocm_devices,
            directml_available=dml_present,
            allow_when_disabled=True,
        )
        _emit(
            {
                "event": "summary",
                "status": "ok",
                "active_device": str(active_device),
                "active_arch": active_arch,
                "active_aotriton_supported": active_aotriton_supported,
                "fallback_chain": list(sr_decision.fallback_chain),
                "dml_available": dml_present,
            },
            out_stream,
        )
        return 0
    finally:
        if out_stream is not None:
            out_stream.close()


if __name__ == "__main__":
    raise SystemExit(main())
