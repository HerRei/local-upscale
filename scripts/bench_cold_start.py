#!/usr/bin/env python3
"""Measure cold-start, warm, and first-ever latency across all LocalSR model families.

Generates deterministic random weights of real architectures (no downloads), measures
each family in isolated subprocesses with cold page cache (F_NOCACHE on macOS,
posix_fadvise POSIX_FADV_DONTNEED on Linux — no sudo/purge required), and emits JSONL.

Each model family produces three records per run (plus median summary):
  (a) cold_prepared : fresh process, one-time caches already on disk, cold page cache
  (b) warm          : second inference in the same process (loaded & compiled)
  (c) first_ever    : fresh process, no one-time caches on disk (conversion/compile included)

Split phases per record (all in milliseconds):
  process_spawn_ms, python_imports_ms, weight_read_ms, weight_transform_ms,
  first_kernel_compile_ms, first_output_ms, peak_rss_mb
"""

from __future__ import annotations

import argparse
import compileall
import hashlib
import json
import os
import platform
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import localsr  # noqa: E402

assert Path(localsr.__file__).resolve().is_relative_to(SRC_ROOT.resolve()), (
    f"Expected localsr under {SRC_ROOT}, got {localsr.__file__}"
)

GIB = 1024**3
MIB = 1024**2
MACOS_F_NOCACHE = 48

ALL_FAMILIES = (
    "worker_startup",
    "cnn_coreml",
    "cnn_mps",
    "kandinsky_sr_mlx",
    "kandinsky_i2i",
    "vosr",
    "seedvr2_3b_q4",
    "flashvsr_mlx",
    "rife",
    "sd_cpp_edit",
    "faces",
    "birefnet",
    "raw_denoise",
)

# Real catalog file sizes in MiB (used for disk-headroom check and reporting when fit-disk scales depth).
REAL_SIZES_MIB: dict[str, float] = {
    "cnn_coreml": 2.48,  # PULSE-64x8 safetensors (+ ~5 MB .mlmodelc)
    "cnn_mps": 67.04,  # RealESRGAN_x4plus.pth (also measures PULSE 2.48 MB)
    "kandinsky_sr_mlx": 4411.17,  # 4243.5 MB GGUF + 167.67 MB VAE (+ 4490 MB MLX cache)
    "kandinsky_i2i": 29420.0,  # 12.04 GB DiT + 15.49 GB Qwen2.5-VL + 1.71 GB CLIP + 0.17 GB VAE
    "vosr": 6972.4,  # 5576.39 MB DiT + 178.42 MB VAE + 1217.59 MB DINOv2
    "seedvr2_3b_q4": 2496.66,  # 1995.34 MB Q4_K_M GGUF + 501.32 MB VAE
    "flashvsr_mlx": 6440.78,  # 5676.07 MB DiT + 575.69 MB LQ_proj + 189.02 MB TCDecoder
    "rife": 24.64,  # flownet_v4.26.pkl
    "sd_cpp_edit": 5290.0,  # FLUX.2 klein 4B Q4_0 + Qwen3-4B Q4 + VAE
    "faces": 72.27,  # 68.51 MB localsr_faces_x1.safetensors + 3.76 MB face_landmarker.task
    "birefnet": 444.47,  # birefnet_general.safetensors
    "raw_denoise": 10.07,  # treenet_denoise.onnx
}


def _swap_used_bytes() -> float:
    if sys.platform != "darwin":
        return 0.0
    try:
        out = subprocess.check_output(["sysctl", "-n", "vm.swapusage"], text=True, timeout=5)
        match = re.search(r"used = ([\d.]+)M", out)
        return float(match.group(1)) * MIB if match else 0.0
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0.0


def available_disk_budget_bytes(directory: Path) -> int:
    """Safe bytes we may write to ``directory`` without crossing the disk/swap floor."""
    free = shutil.disk_usage(directory).free
    if sys.platform == "darwin":
        # mac-mem-guard requires free - (6 GiB - swap_used) >= 15 GiB, and brief requires >= 12 GiB.
        swap_headroom = max(0.0, 6 * GIB - _swap_used_bytes())
        return max(0, int(free - swap_headroom - 15.2 * GIB))
    return max(0, int(free - 12.2 * GIB))


def copy_uncached(src: Path, dst: Path) -> None:
    """Copy ``src`` to ``dst`` while bypassing the OS page cache so reads start truly cold."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    buf_size = 4 * MIB
    with src.open("rb") as fin, dst.open("wb") as fout:
        if sys.platform == "darwin":
            try:
                import fcntl

                fcntl.fcntl(fout.fileno(), MACOS_F_NOCACHE, 1)
            except (ImportError, OSError):
                pass
        while True:
            chunk = fin.read(buf_size)
            if not chunk:
                break
            fout.write(chunk)
        fout.flush()
        os.fsync(fout.fileno())
        if hasattr(os, "posix_fadvise") and hasattr(os, "POSIX_FADV_DONTNEED"):
            try:
                os.posix_fadvise(fout.fileno(), 0, 0, os.POSIX_FADV_DONTNEED)
            except OSError:
                pass


def drop_page_cache(path: Path) -> Path:
    """Return a cold-page-cache copy of ``path`` (replaces ``path`` atomically)."""
    if path.is_dir():
        for child in path.rglob("*"):
            if child.is_file():
                drop_page_cache(child)
        return path
    cold = path.with_name(f".cold-{path.name}")
    copy_uncached(path, cold)
    os.replace(cold, path)
    return path


def _detect_device(requested: str) -> str:
    if requested != "auto":
        return requested
    import torch

    if sys.platform == "darwin" and torch.backends.mps.is_available():
        return "mps"
    if torch.cuda.is_available():
        return "cuda"
    return "cpu"


def _find_sd_cli(explicit: Path | None) -> Path | None:
    candidates = []
    if explicit is not None:
        candidates.append(explicit)
    env_path = os.environ.get("LOCALSR_EDIT_RUNTIME")
    if env_path:
        candidates.append(Path(env_path))
    candidates.extend(
        [
            ROOT / ".cache" / "edit-runtime" / "sd-cli",
            ROOT.parent / "LocalSR-061" / ".cache" / "edit-runtime" / "sd-cli",
            ROOT / "desktop" / "src-tauri" / "resources" / "edit" / "sd-cli",
        ]
    )
    for cand in candidates:
        if cand.is_file() and os.access(cand, os.X_OK):
            return cand
    return None


def _base_env(work_dir: Path) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SRC_ROOT)
    env["PYTHONUTF8"] = "1"
    env["LOCALSR_SPEED_TABLE"] = str(work_dir / "cache" / "speeds.json")
    env["LOCALSR_PROBE_CACHE"] = str(work_dir / "cache" / "media-runtime.json")
    env["LOCALSR_COREML_CACHE"] = str(work_dir / "cache" / "coreml")
    env["LOCALSR_ONNX_GATE_CACHE"] = str(work_dir / "cache" / "onnx")
    env["LOCALSR_CHECKSUM_CACHE"] = str(work_dir / "cache" / "checksums.json")
    env["LOCALSR_WORK_DIR"] = str(work_dir / "work")
    env["LOCALSR_DISK_RESERVE_BYTES"] = "0"
    return env


def measure_importtime(import_stmt: str, env: dict[str, str], top_n: int = 30) -> dict[str, Any]:
    """Run ``python -X importtime`` and return total ms and top-N modules by self/cumulative us."""
    t0 = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, "-X", "importtime", "-c", import_stmt],
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    wall_ms = (time.perf_counter() - t0) * 1000.0
    entries: list[dict[str, Any]] = []
    for line in proc.stderr.splitlines():
        if not line.startswith("import time:"):
            continue
        parts = line.split("|")
        if len(parts) != 3:
            continue
        try:
            self_us = int(parts[0].replace("import time:", "").strip())
            cum_us = int(parts[1].strip())
            name = parts[2].strip()
        except ValueError:
            continue
        entries.append(
            {
                "module": name,
                "self_ms": round(self_us / 1000.0, 3),
                "cum_ms": round(cum_us / 1000.0, 3),
            }
        )
    top_cum = sorted(entries, key=lambda e: e["cum_ms"], reverse=True)[:top_n]
    top_self = sorted(entries, key=lambda e: e["self_ms"], reverse=True)[:top_n]
    total_self_ms = round(sum(e["self_ms"] for e in entries), 2)
    return {
        "wall_ms": round(wall_ms, 2),
        "total_import_ms": total_self_ms,
        "top_cumulative": top_cum,
        "top_self": top_self,
    }


def _peak_rss_mb_self() -> float:
    try:
        import resource

        val = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        if sys.platform == "darwin":
            return round(val / MIB, 2)
        return round(val / 1024.0, 2)
    except ImportError:
        try:
            import psutil

            return round(psutil.Process().memory_info().rss / MIB, 2)
        except Exception:  # noqa: BLE001
            return 0.0


def _run_child_probe(
    family: str,
    mode: str,
    fixture_dir: Path,
    device: str,
    env: dict[str, str],
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Launch a fresh Python child subprocess to run one family probe and capture spawn + timings."""
    payload = {
        "family": family,
        "mode": mode,
        "fixture_dir": str(fixture_dir),
        "device": device,
        "extra": extra or {},
    }
    t_launch = time.perf_counter()
    env_run = dict(env, LOCALSR_COLD_LAUNCH_TS=f"{t_launch:.9f}")
    proc = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--_child", json.dumps(payload)],
        env=env_run,
        capture_output=True,
        text=True,
        timeout=300,
    )
    if proc.returncode != 0:
        raise RuntimeError(
            f"Child probe failed for {family}/{mode} (rc={proc.returncode}):\n"
            f"STDOUT:\n{proc.stdout[-2000:]}\nSTDERR:\n{proc.stderr[-2000:]}"
        )
    lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("RESULT_JSON:")]
    if not lines:
        raise RuntimeError(f"No RESULT_JSON from {family}/{mode}: {proc.stdout[-1000:]}")
    return json.loads(lines[-1].removeprefix("RESULT_JSON:"))


# ---------------------------------------------------------------------------
# Synthetic weight generators (real architectures, deterministic random weights)
# ---------------------------------------------------------------------------


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(4 * MIB):
            h.update(chunk)
    return h.hexdigest()


def _prep_cnn_coreml(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.pulse.arch import PULSE

    torch.manual_seed(42)
    model = PULSE(dim=64, scale=4, n_blocks=8)
    ckpt = fixture_dir / "synthetic_pulse_64x8.safetensors"
    save_file({k: v.contiguous().half() for k, v in model.state_dict().items()}, str(ckpt))
    return {
        "path": str(ckpt),
        "sha256": _sha256_file(ckpt),
        "scale_mode": "full",
        "bench_size_mb": round(ckpt.stat().st_size / MIB, 2),
    }


def _prep_cnn_mps(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import spandrel.architectures.ESRGAN as E
    import torch

    torch.manual_seed(42)
    net = E.ESRGAN(in_nc=3, out_nc=3, num_filters=64, num_blocks=23, scale=4)
    ckpt = fixture_dir / "synthetic_realesrgan_x4plus.pth"
    torch.save(net.state_dict(), ckpt)
    return {
        "path": str(ckpt),
        "sha256": _sha256_file(ckpt),
        "scale_mode": "full",
        "bench_size_mb": round(ckpt.stat().st_size / MIB, 2),
    }


def _prep_rife(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import torch

    from localsr.video_models.rife.ifnet import IFNet

    torch.manual_seed(42)
    net = IFNet()
    ckpt = fixture_dir / "synthetic_flownet_v4.26.pkl"
    torch.save({f"module.{k}": v for k, v in net.state_dict().items()}, ckpt)
    return {
        "path": str(ckpt),
        "sha256": _sha256_file(ckpt),
        "scale_mode": "full",
        "bench_size_mb": round(ckpt.stat().st_size / MIB, 2),
    }


def _prep_faces(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import spandrel.architectures.NAFNet as N
    import torch
    from safetensors.torch import save_file

    torch.manual_seed(42)
    # LocalSR Faces is NAFNet width=32, 1x (~68.5 MB in fp32)
    net = N.NAFNet(
        img_channel=3,
        width=32,
        middle_blk_num=12,
        enc_blk_nums=[2, 2, 4, 8],
        dec_blk_nums=[2, 2, 2, 2],
    )
    ckpt = fixture_dir / "synthetic_faces_x1.safetensors"
    save_file({k: v.contiguous().float() for k, v in net.state_dict().items()}, str(ckpt))
    return {
        "path": str(ckpt),
        "sha256": _sha256_file(ckpt),
        "scale_mode": "full",
        "bench_size_mb": round(ckpt.stat().st_size / MIB, 2),
    }


def _prep_birefnet(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.birefnet.model import BiRefNet

    torch.manual_seed(42)
    # Full BiRefNet Swin-L (embed_dim=192, depths=(2,2,18,2), heads=(6,12,24,48), window_size=12) ~444 MB fp16
    model = BiRefNet(embed_dim=192, depths=(2, 2, 18, 2), heads=(6, 12, 24, 48), window_size=12)
    ckpt = fixture_dir / "synthetic_birefnet_general.safetensors"
    save_file(
        {
            k: (v.contiguous().half() if v.is_floating_point() else v.contiguous())
            for k, v in model.state_dict().items()
        },
        str(ckpt),
    )
    return {
        "path": str(ckpt),
        "sha256": _sha256_file(ckpt),
        "scale_mode": "full",
        "bench_size_mb": round(ckpt.stat().st_size / MIB, 2),
    }


def _prep_raw_denoise(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import torch
    import torch.nn as nn

    # 10 MB FP16 ONNX graph matching treenet_denoise.onnx contract:
    # input: [1, 3, 256, 256] fp16, cond: [1, 1] fp16 -> output: [1, 3, 256, 256] fp16
    class SyntheticTreeNet(nn.Module):
        def __init__(self) -> None:
            super().__init__()
            self.head = nn.Conv2d(3, 128, 3, padding=1)
            self.cond_fc = nn.Linear(1, 128)
            self.blocks = nn.ModuleList(
                [
                    nn.Sequential(
                        nn.Conv2d(128, 128, 3, padding=1),
                        nn.ReLU(),
                        nn.Conv2d(128, 128, 3, padding=1),
                    )
                    for _ in range(16)
                ]
            )
            self.tail = nn.Conv2d(128, 3, 3, padding=1)

        def forward(self, x: torch.Tensor, cond: torch.Tensor) -> torch.Tensor:
            h = self.head(x) + self.cond_fc(cond).view(1, 128, 1, 1)
            for blk in self.blocks:
                h = h + blk(h)
            return x + self.tail(h)

    torch.manual_seed(42)
    net = SyntheticTreeNet().half().eval()
    onnx_path = fixture_dir / "treenet_denoise.onnx"
    x = torch.zeros(1, 3, 256, 256, dtype=torch.float16)
    c = torch.zeros(1, 1, dtype=torch.float16)
    torch.onnx.export(
        net,
        (x, c),
        str(onnx_path),
        input_names=["input", "cond"],
        output_names=["output"],
        opset_version=17,
        dynamo=False,
    )
    return {
        "path": str(onnx_path),
        "scale_mode": "full",
        "bench_size_mb": round(onnx_path.stat().st_size / MIB, 2),
    }


def _prep_kandinsky_sr_mlx(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import gguf
    import numpy as np
    import torch
    from diffusers.models import AutoencoderKL
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_sr.engine import GGUF_ARCHITECTURE, VAE_CONFIG
    from localsr.image_models.kandinsky_sr.transformer import (
        KandinskyImageSRBakedTransformer,
        TransformerConfig,
        keeps_fp32,
    )

    budget = available_disk_budget_bytes(fixture_dir)
    use_full = scale == "full" or (scale == "auto" and budget > 9.5 * GIB)
    if use_full:
        cfg = TransformerConfig()
        scale_mode = "full"
    else:
        # Real width/heads/attention geometry, 3 visual blocks instead of 50 (~260 MB GGUF + ~275 MB MLX cache + 168 MB VAE)
        cfg = TransformerConfig(num_visual_blocks=3)
        scale_mode = "fit-disk(3/50-blocks)"

    torch.manual_seed(42)
    rng = np.random.default_rng(42)
    with torch.device("meta"):
        dit = KandinskyImageSRBakedTransformer(cfg)

    gguf_path = fixture_dir / "Kandinsky-ImageSR-2.0-x1-Q8_0.gguf"
    writer = gguf.GGUFWriter(str(gguf_path), GGUF_ARCHITECTURE)
    q8 = gguf.GGMLQuantizationType.Q8_0
    block_q8, packet_q8 = gguf.GGML_QUANT_SIZES[q8]
    entries = []
    for name, tensor in dit.state_dict().items():
        owner, _, param = name.rpartition(".")
        is_linear_weight = param == "weight" and isinstance(
            dit.get_submodule(owner), torch.nn.Linear
        )
        shape = tuple(tensor.shape)
        if is_linear_weight:
            raw_shape = (*shape[:-1], shape[-1] // block_q8 * packet_q8)
            length = int(np.prod(raw_shape))
            writer.add_tensor_info(name, raw_shape, np.dtype(np.uint8), length, q8)
            entries.append((name, shape, q8, length))
        else:
            dtype = (
                gguf.GGMLQuantizationType.F32 if keeps_fp32(name) else gguf.GGMLQuantizationType.F16
            )
            np_dt = (
                np.dtype(np.float32)
                if dtype == gguf.GGMLQuantizationType.F32
                else np.dtype(np.float16)
            )
            length = int(np.prod(shape)) * np_dt.itemsize
            writer.add_tensor_info(name, shape, np_dt, length, dtype)
            entries.append((name, shape, dtype, length))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_ti_data_to_file()
    for _name, shape, dtype, length in entries:
        if dtype == q8:
            data = rng.integers(0, 256, (length // packet_q8, packet_q8), dtype=np.uint8)
            scale_u16 = np.float16(0.001).view(np.uint16)
            data[:, 0] = int(scale_u16) & 255
            data[:, 1] = int(scale_u16) >> 8
            writer.write_tensor_data(data)
        elif dtype == gguf.GGMLQuantizationType.F32:
            arr = (rng.standard_normal(shape) * 0.01).astype(np.float32)
            writer.write_tensor_data(arr)
        else:
            arr = (rng.standard_normal(shape) * 0.01).astype(np.float16)
            writer.write_tensor_data(arr)
    writer.close()

    with torch.device("meta"):
        vae = AutoencoderKL(**VAE_CONFIG)
    vae_state = {
        k: (
            torch.randn(v.shape, dtype=torch.bfloat16) * 0.005
            if v.is_floating_point()
            else torch.zeros(v.shape, dtype=v.dtype)
        )
        for k, v in vae.state_dict().items()
    }
    vae_path = fixture_dir / "flux1_schnell_vae.safetensors"
    save_file(vae_state, str(vae_path))
    total_mb = (gguf_path.stat().st_size + vae_path.stat().st_size) / MIB
    return {
        "gguf_path": str(gguf_path),
        "vae_path": str(vae_path),
        "num_visual_blocks": cfg.num_visual_blocks,
        "scale_mode": scale_mode,
        "bench_size_mb": round(total_mb, 2),
    }


def _prep_kandinsky_i2i(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import torch
    from diffusers.models import AutoencoderKL
    from diffusers.models.transformers import Kandinsky5Transformer3DModel
    from safetensors.torch import save_file

    from localsr.image_models.kandinsky_i2i.engine import DIT_CONFIG, VAE_CONFIG

    budget = available_disk_budget_bytes(fixture_dir)
    use_full = scale == "full" or (scale == "auto" and budget > 30 * GIB)
    dit_cfg = dict(DIT_CONFIG)
    if not use_full:
        dit_cfg["num_visual_blocks"] = 2
        dit_cfg["num_text_blocks"] = 1
        scale_mode = "fit-disk(2/50-dit+full-vae)"
    else:
        scale_mode = "full"

    torch.manual_seed(42)
    with torch.device("meta"):
        dit = Kandinsky5Transformer3DModel(**dit_cfg)
    dit_state = {
        k: (
            torch.randn(v.shape, dtype=torch.bfloat16) * 0.005
            if v.is_floating_point()
            else torch.zeros(v.shape, dtype=v.dtype)
        )
        for k, v in dit.state_dict().items()
    }
    dit_path = fixture_dir / "kandinsky_5_i2i_lite_transformer_bf16.safetensors"
    save_file(dit_state, str(dit_path))
    del dit_state

    with torch.device("meta"):
        vae = AutoencoderKL(**VAE_CONFIG)
    vae_state = {
        k: (
            torch.randn(v.shape, dtype=torch.bfloat16) * 0.005
            if v.is_floating_point()
            else torch.zeros(v.shape, dtype=v.dtype)
        )
        for k, v in vae.state_dict().items()
    }
    vae_path = fixture_dir / "flux1_schnell_vae.safetensors"
    save_file(vae_state, str(vae_path))
    del vae_state
    total_mb = (dit_path.stat().st_size + vae_path.stat().st_size) / MIB
    return {
        "dit_path": str(dit_path),
        "vae_path": str(vae_path),
        "dit_cfg": dit_cfg,
        "scale_mode": scale_mode,
        "bench_size_mb": round(total_mb, 2),
    }


def _prep_vosr(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import torch
    from safetensors.torch import save_file

    from localsr.image_models.vosr.dino import DinoVisionTransformer
    from localsr.image_models.vosr.dit import LightningDiT
    from localsr.image_models.vosr.vae import QwenVAE

    budget = available_disk_budget_bytes(fixture_dir)
    use_full = scale == "full" or (scale == "auto" and budget > 8 * GIB)
    dit_depth = 28 if use_full else 2
    dino_depth = 24 if use_full else 2
    scale_mode = "full" if use_full else "fit-disk(2/28-dit+2/24-dino+full-vae)"

    torch.manual_seed(42)
    with torch.device("meta"):
        dit = LightningDiT(depth=dit_depth)
    dit_path = fixture_dir / "ema_model.safetensors"
    save_file(
        {
            k: (
                torch.randn(v.shape, dtype=torch.bfloat16) * 0.005
                if v.is_floating_point()
                else torch.zeros(v.shape, dtype=v.dtype)
            )
            for k, v in dit.state_dict().items()
        },
        str(dit_path),
    )

    with torch.device("meta"):
        vae = QwenVAE()
    vae_path = fixture_dir / "diffusion_pytorch_model.safetensors"
    save_file(
        {
            k: (
                torch.randn(v.shape, dtype=torch.float32) * 0.005
                if v.is_floating_point()
                else torch.zeros(v.shape, dtype=v.dtype)
            )
            for k, v in vae.state_dict().items()
        },
        str(vae_path),
    )

    with torch.device("meta"):
        dino = DinoVisionTransformer(depth=dino_depth)
    dino_path = fixture_dir / "dinov2_vitl14_pretrain.pth"
    torch.save(
        {
            k: (
                torch.randn(v.shape, dtype=torch.float32) * 0.005
                if v.is_floating_point()
                else torch.zeros(v.shape, dtype=v.dtype)
            )
            for k, v in dino.state_dict().items()
        },
        dino_path,
    )
    total_mb = (dit_path.stat().st_size + vae_path.stat().st_size + dino_path.stat().st_size) / MIB
    return {
        "dit_path": str(dit_path),
        "vae_path": str(vae_path),
        "dino_path": str(dino_path),
        "dit_depth": dit_depth,
        "dino_depth": dino_depth,
        "scale_mode": scale_mode,
        "bench_size_mb": round(total_mb, 2),
    }


def _prep_seedvr2_3b_q4(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import gguf
    import numpy as np
    import torch
    from safetensors.torch import save_file

    os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")
    from localsr.video_models.seedvr2 import engine as adapter
    from localsr.video_models.seedvr2.vendor.common.config import create_object, load_config
    from localsr.video_models.seedvr2.vendor.utils import model_registry  # noqa: F401

    budget = available_disk_budget_bytes(fixture_dir)
    use_full = scale == "full" or (scale == "auto" and budget > 3.2 * GIB)
    config = load_config(os.path.join(adapter.PACKAGE_DIR, "configs_3b", "main.yaml"))
    if not use_full:
        config.dit.model.num_layers = 4
        config.dit.model.mm_layers = 2
        scale_mode = "fit-disk(4/32-layers+full-vae)"
    else:
        scale_mode = "full"

    rng = np.random.default_rng(42)
    with torch.device("meta"):
        dit = create_object(config.dit.model)

    q4 = gguf.GGMLQuantizationType.Q4_K
    q8 = gguf.GGMLQuantizationType.Q8_0
    blk4, pkt4 = gguf.GGML_QUANT_SIZES[q4]
    blk8, pkt8 = gguf.GGML_QUANT_SIZES[q8]

    gguf_path = fixture_dir / "seedvr2_ema_3b-Q4_K_M.gguf"
    writer = gguf.GGUFWriter(str(gguf_path), "seedvr")
    entries = []
    for name, tensor in dit.state_dict().items():
        shape = tuple(tensor.shape)
        if name.endswith(".weight") and len(shape) == 2 and shape[-1] % blk4 == 0:
            raw_shape = (shape[0], shape[1] // blk4 * pkt4)
            length = int(np.prod(raw_shape))
            writer.add_tensor_info(name, raw_shape, np.dtype(np.uint8), length, q4)
            entries.append((shape, q4, length, pkt4))
        elif name.endswith(".weight") and len(shape) == 2 and shape[-1] % blk8 == 0:
            raw_shape = (shape[0], shape[1] // blk8 * pkt8)
            length = int(np.prod(raw_shape))
            writer.add_tensor_info(name, raw_shape, np.dtype(np.uint8), length, q8)
            entries.append((shape, q8, length, pkt8))
        else:
            length = int(np.prod(shape)) * 2
            writer.add_tensor_info(
                name, shape, np.dtype(np.float16), length, gguf.GGMLQuantizationType.F16
            )
            entries.append((shape, gguf.GGMLQuantizationType.F16, length, 2))
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_ti_data_to_file()
    for shape, dtype, length, pkt in entries:
        if dtype in (q4, q8):
            data = rng.integers(0, 256, (length // pkt, pkt), dtype=np.uint8)
            d = np.float16(0.0005).view(np.uint16)
            data[:, 0] = int(d) & 255
            data[:, 1] = int(d) >> 8
            if dtype == q4:
                data[:, 2] = int(d) & 255
                data[:, 3] = int(d) >> 8
            writer.write_tensor_data(data)
        else:
            writer.write_tensor_data((rng.standard_normal(shape) * 0.01).astype(np.float16))
    writer.close()

    from omegaconf import OmegaConf

    vae_extra = load_config(
        os.path.join(
            adapter.PACKAGE_DIR, "src", "models", "video_vae_v3", "s8_c16_t4_inflation_sd3.yaml"
        )
    )
    vae_cfg = OmegaConf.merge(config.vae.model, vae_extra)
    with torch.device("meta"):
        vae = create_object(vae_cfg)
    vae_path = fixture_dir / "ema_vae_fp16.safetensors"
    save_file(
        {
            k: (
                torch.randn(v.shape, dtype=torch.float16) * 0.005
                if v.is_floating_point()
                else torch.zeros(v.shape, dtype=v.dtype)
            )
            for k, v in vae.state_dict().items()
        },
        str(vae_path),
    )
    total_mb = (gguf_path.stat().st_size + vae_path.stat().st_size) / MIB
    return {
        "gguf_path": str(gguf_path),
        "vae_path": str(vae_path),
        "num_layers": int(config.dit.model.num_layers),
        "mm_layers": int(config.dit.model.mm_layers),
        "scale_mode": scale_mode,
        "bench_size_mb": round(total_mb, 2),
    }


def _prep_flashvsr_mlx(fixture_dir: Path, scale: str) -> dict[str, Any]:
    import mlx.utils
    import numpy as np
    import torch
    from safetensors.torch import save_file

    from localsr.video_models.flashvsr.mlx_flashvsr.dit import WAN_1_3B_CONFIG
    from localsr.video_models.flashvsr.mlx_flashvsr.lq_proj import Causal_LQ4x_Proj
    from localsr.video_models.flashvsr.mlx_flashvsr.model import WanModel
    from localsr.video_models.flashvsr.mlx_flashvsr.tcdecoder import build_tcdecoder

    budget = available_disk_budget_bytes(fixture_dir)
    use_full = scale == "full" or (scale == "auto" and budget > 7.5 * GIB)
    cfg = dict(WAN_1_3B_CONFIG)
    if not use_full:
        cfg["num_layers"] = 3
        scale_mode = "fit-disk(3/30-layers+full-tcdecoder)"
    else:
        scale_mode = "full"

    rng = np.random.default_rng(42)

    def _to_pytorch_shape(key: str, shape: tuple[int, ...]) -> tuple[int, ...]:
        if len(shape) == 4:
            # MLX OHWI -> PyTorch OIHW
            return (shape[0], shape[3], shape[1], shape[2])
        if len(shape) == 5:
            # MLX OTHWI -> PyTorch OITWH
            return (shape[0], shape[4], shape[1], shape[2], shape[3])
        return shape

    dit = WanModel(**cfg)
    dit_params = dict(mlx.utils.tree_flatten(dit.parameters()))
    dit_pt = {}
    for k, arr in dit_params.items():
        pt_shape = _to_pytorch_shape(k, tuple(arr.shape))
        dit_pt[k] = torch.from_numpy((rng.standard_normal(pt_shape) * 0.005).astype(np.float32))
    dit_path = fixture_dir / "diffusion_pytorch_model_streaming_dmd.safetensors"
    save_file(dit_pt, str(dit_path))
    del dit, dit_params, dit_pt

    lq = Causal_LQ4x_Proj(in_dim=3, out_dim=cfg["dim"], layer_num=1)
    lq_params = dict(mlx.utils.tree_flatten(lq.parameters()))
    lq_pt = {
        k: torch.from_numpy(
            (rng.standard_normal(_to_pytorch_shape(k, tuple(a.shape))) * 0.005).astype(np.float16)
        ).to(torch.bfloat16)
        for k, a in lq_params.items()
    }
    lq_path = fixture_dir / "LQ_proj_in.ckpt"
    torch.save(lq_pt, lq_path)
    del lq, lq_params, lq_pt

    tcd = build_tcdecoder(
        new_channels=(512, 256, 128, 128),
        new_latent_channels=16 + 768,
    )
    tcd_params = dict(mlx.utils.tree_flatten(tcd.parameters()))
    tcd_pt = {
        k: torch.from_numpy(
            (rng.standard_normal(_to_pytorch_shape(k, tuple(a.shape))) * 0.005).astype(np.float32)
        )
        for k, a in tcd_params.items()
    }
    tcd_path = fixture_dir / "TCDecoder.ckpt"
    torch.save(tcd_pt, tcd_path)
    del tcd, tcd_params, tcd_pt

    total_mb = (dit_path.stat().st_size + lq_path.stat().st_size + tcd_path.stat().st_size) / MIB
    return {
        "dit_path": str(dit_path),
        "lq_path": str(lq_path),
        "tcd_path": str(tcd_path),
        "num_layers": int(cfg["num_layers"]),
        "scale_mode": scale_mode,
        "bench_size_mb": round(total_mb, 2),
    }


def _prep_sd_cpp_edit(fixture_dir: Path, scale: str, sd_cli: Path | None) -> dict[str, Any]:
    if sd_cli is None:
        return {"skipped": "sd-cli binary not found"}
    # Use a compact synthetic GGUF file if disk is tight, or full FLUX.2 Klein 4B Q4_0 if roomy.
    import gguf
    import numpy as np

    budget = available_disk_budget_bytes(fixture_dir)
    use_full = scale == "full" or (scale == "auto" and budget > 6.5 * GIB)
    # Build a synthetic GGUF to measure cold mmap + sd-cli spawn/probe cleanly.
    gguf_path = fixture_dir / "synthetic_edit_q4_0.gguf"
    q4 = gguf.GGMLQuantizationType.Q4_0
    blk, pkt = gguf.GGML_QUANT_SIZES[q4]
    rng = np.random.default_rng(42)
    n_tensors = 32 if use_full else 4
    rows, cols = (3072, 3072)
    writer = gguf.GGUFWriter(str(gguf_path), "flux")
    raw_shape = (rows, cols // blk * pkt)
    length = int(np.prod(raw_shape))
    for idx in range(n_tensors):
        writer.add_tensor_info(f"blk.{idx}.weight", raw_shape, np.dtype(np.uint8), length, q4)
    writer.write_header_to_file()
    writer.write_kv_data_to_file()
    writer.write_ti_data_to_file()
    block_bytes = rng.integers(0, 256, (length // pkt, pkt), dtype=np.uint8)
    for _ in range(n_tensors):
        writer.write_tensor_data(block_bytes)
    writer.close()
    return {
        "sd_cli": str(sd_cli),
        "gguf_path": str(gguf_path),
        "scale_mode": "full" if use_full else "fit-disk(probe+mmap-bench)",
        "bench_size_mb": round(gguf_path.stat().st_size / MIB, 2),
    }


# ---------------------------------------------------------------------------
# Child subprocess probe runners (one per family)
# ---------------------------------------------------------------------------


def _child_run(payload: dict[str, Any]) -> dict[str, Any]:
    t_entry = time.perf_counter()
    launch_ts = float(os.environ.get("LOCALSR_COLD_LAUNCH_TS", f"{t_entry:.9f}"))
    spawn_ms = max(0.0, (t_entry - launch_ts) * 1000.0)
    family = payload["family"]
    mode = payload["mode"]  # "first_ever" | "cold_prepared"
    device = payload["device"]
    extra = payload["extra"]

    def _result(
        *,
        cold_imports_ms: float,
        cold_read_ms: float,
        cold_transform_ms: float,
        cold_kernel_ms: float,
        cold_first_out_ms: float,
        warm_read_ms: float,
        warm_transform_ms: float,
        warm_kernel_ms: float,
        warm_first_out_ms: float,
        notes: str = "",
    ) -> dict[str, Any]:
        peak = _peak_rss_mb_self()
        return {
            "family": family,
            "mode": mode,
            "device": device,
            "localsr_file": localsr.__file__,
            "cold": {
                "process_spawn_ms": round(spawn_ms, 2),
                "python_imports_ms": round(cold_imports_ms, 2),
                "weight_read_ms": round(cold_read_ms, 2),
                "weight_transform_ms": round(cold_transform_ms, 2),
                "first_kernel_compile_ms": round(cold_kernel_ms, 2),
                "first_output_ms": round(cold_first_out_ms, 2),
                "peak_rss_mb": peak,
            },
            "warm": {
                "process_spawn_ms": 0.0,
                "python_imports_ms": 0.0,
                "weight_read_ms": round(warm_read_ms, 2),
                "weight_transform_ms": round(warm_transform_ms, 2),
                "first_kernel_compile_ms": round(warm_kernel_ms, 2),
                "first_output_ms": round(warm_first_out_ms, 2),
                "peak_rss_mb": peak,
            },
            "notes": notes,
        }

    def _sync(dev: str) -> None:
        import torch

        if dev == "mps" and torch.backends.mps.is_available():
            torch.mps.synchronize()
        elif dev == "cuda" and torch.cuda.is_available():
            torch.cuda.synchronize()

    if family == "cnn_coreml":
        t0 = time.perf_counter()
        import torch

        from localsr.core.coreml_runtime import CoreMLImageDescriptor, coreml_available
        from localsr.core.inference import InferenceEngine
        from localsr.core.model_adapter import ModelAdapter

        imports_ms = (time.perf_counter() - t0) * 1000.0
        if not coreml_available():
            return _result(
                cold_imports_ms=imports_ms,
                cold_read_ms=0,
                cold_transform_ms=0,
                cold_kernel_ms=0,
                cold_first_out_ms=0,
                warm_read_ms=0,
                warm_transform_ms=0,
                warm_kernel_ms=0,
                warm_first_out_ms=0,
                notes="Core ML unavailable on this platform",
            )
        path = extra["path"]
        adapter = ModelAdapter(allow_unverified_checkpoints=True)
        adapter.approved_checkpoint = (path, extra["sha256"])
        engine = InferenceEngine(adapter)
        engine.neural_engine_enabled = True
        t_r0 = time.perf_counter()
        info = adapter.inspect(path)
        engine.load_model(path, device, "auto", info, safe_memory=False)
        read_ms = (time.perf_counter() - t_r0) * 1000.0
        engine.prepare_tiles(256, 32, path)
        entry = engine.loaded_entry(path)
        model = entry[0]
        t_tr0 = time.perf_counter()
        if isinstance(model, CoreMLImageDescriptor):
            model.load_program()
        transform_ms = (time.perf_counter() - t_tr0) * 1000.0

        tile = torch.rand(1, 3, 320, 320, device=device, dtype=torch.float32)
        _sync(device)
        t_k0 = time.perf_counter()
        with torch.inference_mode():
            _ = model(tile)
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0

        t_w0 = time.perf_counter()
        with torch.inference_mode():
            _ = model(tile)
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        total_cold = spawn_ms + imports_ms + read_ms + transform_ms + first_call_ms
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=transform_ms,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=total_cold,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "cnn_mps":
        t0 = time.perf_counter()
        import torch

        from localsr.core.inference import InferenceEngine
        from localsr.core.model_adapter import ModelAdapter

        imports_ms = (time.perf_counter() - t0) * 1000.0
        path = extra["path"]
        adapter = ModelAdapter(allow_unverified_checkpoints=True)
        adapter.approved_checkpoint = (path, extra["sha256"])
        engine = InferenceEngine(adapter)
        engine.neural_engine_enabled = False
        t_r0 = time.perf_counter()
        info = adapter.inspect(path)
        engine.load_model(
            path, device, "fp16" if device != "cpu" else "fp32", info, safe_memory=False
        )
        _sync(device)
        read_ms = (time.perf_counter() - t_r0) * 1000.0
        entry = engine.loaded_entry(path)
        model = entry[0]
        dtype = torch.float16 if device != "cpu" else torch.float32
        tile = torch.rand(1, 3, 128, 128, device=device, dtype=dtype)
        _sync(device)
        t_k0 = time.perf_counter()
        with torch.inference_mode():
            _ = model(tile)
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0

        t_w0 = time.perf_counter()
        with torch.inference_mode():
            _ = model(tile)
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        total_cold = spawn_ms + imports_ms + read_ms + first_call_ms
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=0.0,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=total_cold,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "rife":
        t0 = time.perf_counter()
        import numpy as np

        from localsr.video_models.rife.engine import RifeSynthesizer

        imports_ms = (time.perf_counter() - t0) * 1000.0
        path = Path(extra["path"])
        t_r0 = time.perf_counter()
        synth = RifeSynthesizer(path, device)
        _sync(device)
        read_ms = (time.perf_counter() - t_r0) * 1000.0
        frame_a = np.full((128, 128, 3), 80, dtype=np.uint8)
        frame_b = np.full((128, 128, 3), 120, dtype=np.uint8)
        t_k0 = time.perf_counter()
        _ = synth.synthesize(frame_a, frame_b, [0.5])
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        _ = synth.synthesize(frame_a, frame_b, [0.5])
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=0.0,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "faces":
        t0 = time.perf_counter()
        import numpy as np
        import torch

        from localsr.core.coreml_runtime import CoreMLImageDescriptor, coreml_available
        from localsr.core.faces.model import torch_restorer
        from localsr.core.inference import InferenceEngine
        from localsr.core.model_adapter import ModelAdapter

        imports_ms = (time.perf_counter() - t0) * 1000.0
        import localsr.core.coreml_runtime as coreml_runtime

        path = extra["path"]
        if coreml_available():
            coreml_runtime.COREML_UNITS_OVERRIDE = {
                **coreml_runtime.COMPUTE_UNITS,
                "NAFNet": (coreml_runtime.NEURAL_ENGINE, coreml_runtime.CORE_ML_GPU),
            }
        adapter = ModelAdapter(allow_unverified_checkpoints=True)
        adapter.approved_checkpoint = (path, extra["sha256"])
        engine = InferenceEngine(adapter)
        engine.neural_engine_enabled = coreml_available()
        t_r0 = time.perf_counter()
        info = adapter.inspect(path)
        engine.load_model(path, device, "auto", info, safe_memory=False)
        _sync(device)
        read_ms = (time.perf_counter() - t_r0) * 1000.0
        engine.prepare_tiles(512, 0, path)
        entry = engine.loaded_entry(path)
        model, target_dev, dtype = entry[0], entry[1], entry[2]
        t_tr0 = time.perf_counter()
        if isinstance(model, CoreMLImageDescriptor):
            model.load_program()
        transform_ms = (time.perf_counter() - t_tr0) * 1000.0
        restorer = torch_restorer(model, target_dev, dtype, batch=1)
        crop = np.random.default_rng(1).uniform(0, 1, (1, 512, 512, 3)).astype(np.float32)
        t_k0 = time.perf_counter()
        _ = restorer(crop)
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        _ = restorer(crop)
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=transform_ms,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + transform_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "birefnet":
        t0 = time.perf_counter()
        import torch
        from safetensors.torch import load_file

        from localsr.image_models.birefnet import load_birefnet_descriptor

        imports_ms = (time.perf_counter() - t0) * 1000.0
        path = extra["path"]
        t_r0 = time.perf_counter()
        state = load_file(path, device="cpu")
        read_ms = (time.perf_counter() - t_r0) * 1000.0
        t_tr0 = time.perf_counter()
        desc = load_birefnet_descriptor(state)
        del state
        dtype = torch.float16 if device != "cpu" else torch.float32
        desc.to(device=device, dtype=dtype).eval()
        _sync(device)
        transform_ms = (time.perf_counter() - t_tr0) * 1000.0
        x = torch.rand(1, 3, 512, 512, device=device, dtype=dtype)
        t_k0 = time.perf_counter()
        with torch.inference_mode():
            _ = desc(x)
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        with torch.inference_mode():
            _ = desc(x)
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=transform_ms,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + transform_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "raw_denoise":
        t0 = time.perf_counter()
        import numpy as np

        from localsr.core.raw_denoise import _Network

        imports_ms = (time.perf_counter() - t0) * 1000.0
        path = extra["path"]
        t_r0 = time.perf_counter()
        net = _Network(path, iso=1600, conditioned=True)
        load_ms = (time.perf_counter() - t_r0) * 1000.0
        win = np.random.default_rng(1).uniform(0, 1, (256, 256, 3)).astype(np.float32)
        t_k0 = time.perf_counter()
        _ = net(win)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        _ = net(win)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=load_ms,
            cold_transform_ms=0.0,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + load_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "kandinsky_sr_mlx":
        t0 = time.perf_counter()
        import mlx.core as mx
        import torch

        from localsr.image_models.kandinsky_sr.engine import load_vae
        from localsr.image_models.kandinsky_sr.mlx_cache import prepare as mlx_prepare
        from localsr.image_models.kandinsky_sr.mlx_dit import TorchMLXDiT
        from localsr.image_models.kandinsky_sr.transformer import TransformerConfig

        imports_ms = (time.perf_counter() - t0) * 1000.0
        cfg = TransformerConfig(num_visual_blocks=int(extra["num_visual_blocks"]))
        gguf_path = Path(extra["gguf_path"])
        vae_path = Path(extra["vae_path"])

        t_tr0 = time.perf_counter()
        cache_path = mlx_prepare(gguf_path, config=cfg)
        transform_ms = (time.perf_counter() - t_tr0) * 1000.0

        t_r0 = time.perf_counter()
        vae = load_vae(vae_path, device=torch.device(device), dtype=torch.bfloat16)
        dit = TorchMLXDiT(cfg, cache_path)
        _sync(device)
        read_ms = (time.perf_counter() - t_r0) * 1000.0

        # Minimal latent pass through TorchMLXDiT (1x1x128x128x16 real baked latent tile)
        latent = torch.zeros(
            1,
            1,
            cfg.baked_latent_size,
            cfg.baked_latent_size,
            cfg.in_visual_dim,
            dtype=torch.bfloat16,
        )
        t_idx = torch.tensor(0, dtype=torch.long)
        t_k0 = time.perf_counter()
        _ = dit(latent, t_idx)
        mx.synchronize()
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0

        t_w0 = time.perf_counter()
        _ = dit(latent, t_idx)
        mx.synchronize()
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        del vae, dit
        mx.clear_cache()
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=transform_ms,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + transform_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
            notes=f"mlx_cache_existed={mode == 'cold_prepared'}",
        )

    if family == "kandinsky_i2i":
        t0 = time.perf_counter()
        import torch
        from diffusers.models import AutoencoderKL
        from diffusers.models.transformers import Kandinsky5Transformer3DModel

        from localsr.image_models.kandinsky_i2i.engine import VAE_CONFIG
        from localsr.image_models.kandinsky_i2i.pread_loader import (
            PreadSafetensorsReader,
            assign_tensor,
            replace_linear_with_q8,
        )

        imports_ms = (time.perf_counter() - t0) * 1000.0
        dit_path = Path(extra["dit_path"])
        vae_path = Path(extra["vae_path"])
        dit_cfg = extra["dit_cfg"]
        dev = torch.device(device)

        t_r0 = time.perf_counter()
        with torch.device("meta"):
            dit = Kandinsky5Transformer3DModel(**dit_cfg)
        with PreadSafetensorsReader(dit_path) as reader:
            for name in reader.keys():
                tensor = reader.get_tensor(name, clone=False)
                owner_name, _, attr = name.rpartition(".")
                owner = dit.get_submodule(owner_name) if owner_name else dit
                if (
                    attr == "weight"
                    and isinstance(owner, torch.nn.Linear)
                    and tensor.ndim == 2
                    and tensor.shape[1] % 32 == 0
                ):
                    replace_linear_with_q8(
                        dit, name, tensor, device=dev, compute_dtype=torch.bfloat16
                    )
                else:
                    assign_tensor(dit, name, tensor.to(device=dev, dtype=torch.bfloat16))
        with torch.device("meta"):
            vae = AutoencoderKL(**VAE_CONFIG)
        with PreadSafetensorsReader(vae_path) as vreader:
            state = {
                name: vreader.get_tensor(name, clone=False).to(device=dev, dtype=torch.bfloat16)
                for name in vreader.keys()
            }
            vae.load_state_dict(state, strict=True, assign=True)
            del state
        _sync(device)
        load_quant_ms = (time.perf_counter() - t_r0) * 1000.0

        sample = torch.zeros(1, 3, 128, 128, device=dev, dtype=torch.bfloat16)
        t_k0 = time.perf_counter()
        with torch.inference_mode():
            z = vae.encode(sample).latent_dist.mean
            _ = vae.decode(z).sample
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        with torch.inference_mode():
            z = vae.encode(sample).latent_dist.mean
            _ = vae.decode(z).sample
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=load_quant_ms,
            cold_transform_ms=0.0,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + load_quant_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
            notes="pread+Q8-on-the-fly+VAE-roundtrip",
        )

    if family == "vosr":
        t0 = time.perf_counter()
        import torch

        from localsr.image_models.vosr.dino import DinoVisionTransformer
        from localsr.image_models.vosr.dit import LightningDiT
        from localsr.image_models.vosr.vae import QwenVAE
        from localsr.image_models.vosr.weights import load_encoder, load_safetensors

        imports_ms = (time.perf_counter() - t0) * 1000.0
        dev = torch.device(device)
        dtype = torch.bfloat16 if device != "cpu" else torch.float32
        t_r0 = time.perf_counter()
        with torch.device("meta"):
            dit = LightningDiT(depth=int(extra["dit_depth"]))
            vae = QwenVAE()
            dino = DinoVisionTransformer(depth=int(extra["dino_depth"]))
        load_safetensors(dit, Path(extra["dit_path"]), device=dev, dtype=dtype)
        load_safetensors(vae, Path(extra["vae_path"]), device=dev, dtype=torch.float32)
        load_encoder(dino, Path(extra["dino_path"]), device=dev, dtype=dtype)
        _sync(device)
        read_ms = (time.perf_counter() - t_r0) * 1000.0

        img = torch.zeros(1, 3, 128, 128, device=dev, dtype=torch.float32)
        t_k0 = time.perf_counter()
        with torch.inference_mode():
            z = vae.encode(img)
            _ = vae.decode(z)
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        with torch.inference_mode():
            z = vae.encode(img)
            _ = vae.decode(z)
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=0.0,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "seedvr2_3b_q4":
        t0 = time.perf_counter()
        os.environ.setdefault("SEEDVR2_OPTIMIZATIONS_LOGGED", "1")
        import torch
        from safetensors.torch import load_file

        from localsr.video_models.seedvr2 import engine as adapter
        from localsr.video_models.seedvr2.vendor.common.config import create_object, load_config
        from localsr.video_models.seedvr2.vendor.core import model_loader
        from localsr.video_models.seedvr2.vendor.utils import model_registry  # noqa: F401
        from localsr.video_models.seedvr2.vendor.utils.debug import Debug

        imports_ms = (time.perf_counter() - t0) * 1000.0
        debug = Debug(enabled=False)
        dev = torch.device(device)
        config = load_config(os.path.join(adapter.PACKAGE_DIR, "configs_3b", "main.yaml"))
        config.dit.model.num_layers = int(extra["num_layers"])
        config.dit.model.mm_layers = int(extra["mm_layers"])

        t_r0 = time.perf_counter()
        with torch.device("meta"):
            dit = create_object(config.dit.model)
        gguf_state = model_loader._load_gguf_state(extra["gguf_path"], torch.device("cpu"), debug)
        vae_state = load_file(extra["vae_path"], device="cpu")
        read_ms = (time.perf_counter() - t_r0) * 1000.0

        t_tr0 = time.perf_counter()
        model_loader._load_gguf_weights(dit, gguf_state, False, "dit", debug)
        model_loader.initialize_meta_buffers(dit, dev, debug)
        dit.to(dev)
        from omegaconf import OmegaConf

        vae_extra = load_config(
            os.path.join(
                adapter.PACKAGE_DIR, "src", "models", "video_vae_v3", "s8_c16_t4_inflation_sd3.yaml"
            )
        )
        with torch.device("meta"):
            vae = create_object(OmegaConf.merge(config.vae.model, vae_extra))
        vae.load_state_dict(vae_state, strict=True, assign=True)
        vae.to(dev, dtype=torch.float16 if device != "cpu" else torch.float32)
        del gguf_state, vae_state
        _sync(device)
        transform_ms = (time.perf_counter() - t_tr0) * 1000.0

        # Run one quantized linear block + VAE encode to trigger Metal/MPSGraph JIT
        lin = next(m for m in dit.modules() if type(m).__name__ == "GGUFQuantizedLinear")
        x = torch.randn(
            1,
            16,
            lin.in_features,
            device=dev,
            dtype=torch.float16 if device != "cpu" else torch.float32,
        )
        t_k0 = time.perf_counter()
        with torch.inference_mode():
            _ = lin(x)
        _sync(device)
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0
        t_w0 = time.perf_counter()
        with torch.inference_mode():
            _ = lin(x)
        _sync(device)
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=transform_ms,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + transform_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "flashvsr_mlx":
        t0 = time.perf_counter()
        import mlx.core as mx

        from localsr.video_models.flashvsr import mlx_cache
        from localsr.video_models.flashvsr.mlx_flashvsr.block_sparse_attn import (
            block_sparse_attention_metal,
        )
        from localsr.video_models.flashvsr.mlx_flashvsr.convert import load_torch_state_dict
        from localsr.video_models.flashvsr.mlx_flashvsr.dit import WAN_1_3B_CONFIG
        from localsr.video_models.flashvsr.mlx_flashvsr.lq_proj import Causal_LQ4x_Proj
        from localsr.video_models.flashvsr.mlx_flashvsr.model import WanModel
        from localsr.video_models.flashvsr.mlx_flashvsr.tcdecoder import build_tcdecoder

        imports_ms = (time.perf_counter() - t0) * 1000.0
        cfg = dict(WAN_1_3B_CONFIG, num_layers=int(extra["num_layers"]))
        bundle_dir = Path(extra["dit_path"]).parent

        transform_ms = 0.0
        if mlx_cache.cache_enabled() and not mlx_cache.is_cache_valid(bundle_dir):
            t_tr0 = time.perf_counter()
            mlx_cache.prepare_bundle(bundle_dir, dtype="bfloat16", dit_config=cfg)
            transform_ms = (time.perf_counter() - t_tr0) * 1000.0

        t_r0 = time.perf_counter()
        dit = WanModel(**cfg)
        lq = Causal_LQ4x_Proj(in_dim=3, out_dim=cfg["dim"], layer_num=1)
        tcd = build_tcdecoder(
            new_channels=(512, 256, 128, 128),
            new_latent_channels=16 + 768,
        )
        if not mlx_cache.load_cached_into_modules(bundle_dir, dit, lq, tcd):
            load_torch_state_dict(dit, extra["dit_path"], dtype="bfloat16", strict=False)
            load_torch_state_dict(lq, extra["lq_path"], dtype="bfloat16", strict=False)
            load_torch_state_dict(tcd, extra["tcd_path"], dtype="float32", strict=False)
        mx.eval(dit.parameters(), lq.parameters(), tcd.parameters())
        mx.synchronize()
        read_ms = (time.perf_counter() - t_r0) * 1000.0

        # Trigger custom Metal kernel flashvsr_block_sparse_attn JIT
        q = mx.random.normal((1, 2, 128, 128), dtype=mx.float16)
        k = mx.random.normal((1, 2, 128, 128), dtype=mx.float16)
        v = mx.random.normal((1, 2, 128, 128), dtype=mx.float16)
        mask = mx.ones((1, 2, 1, 1), dtype=mx.bool_)
        t_k0 = time.perf_counter()
        out = block_sparse_attention_metal(q, k, v, mask)
        mx.eval(out)
        mx.synchronize()
        first_call_ms = (time.perf_counter() - t_k0) * 1000.0

        t_w0 = time.perf_counter()
        out2 = block_sparse_attention_metal(q, k, v, mask)
        mx.eval(out2)
        mx.synchronize()
        warm_call_ms = (time.perf_counter() - t_w0) * 1000.0
        kernel_ms = max(0.0, first_call_ms - warm_call_ms)
        del dit, lq, tcd
        mx.clear_cache()
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=transform_ms,
            cold_kernel_ms=kernel_ms,
            cold_first_out_ms=spawn_ms + imports_ms + read_ms + transform_ms + first_call_ms,
            warm_read_ms=0.0,
            warm_transform_ms=0.0,
            warm_kernel_ms=0.0,
            warm_first_out_ms=warm_call_ms,
        )

    if family == "sd_cpp_edit":
        t0 = time.perf_counter()
        from localsr.core.image_edit import check_runtime, probe_runtime

        imports_ms = (time.perf_counter() - t0) * 1000.0
        sd_cli = Path(extra["sd_cli"])
        gguf_path = Path(extra["gguf_path"])
        t_p0 = time.perf_counter()
        check_runtime(str(sd_cli))
        probe_ms = (time.perf_counter() - t_p0) * 1000.0

        # Cold sequential read / mmap fault-in of the synthetic GGUF
        t_r0 = time.perf_counter()
        with gguf_path.open("rb") as f:
            while f.read(4 * MIB):
                pass
        read_ms = (time.perf_counter() - t_r0) * 1000.0

        t_l0 = time.perf_counter()
        probe_runtime(sd_cli, "--list-devices")
        list_ms = (time.perf_counter() - t_l0) * 1000.0

        t_w0 = time.perf_counter()
        check_runtime(str(sd_cli))
        warm_check_ms = (time.perf_counter() - t_w0) * 1000.0
        return _result(
            cold_imports_ms=imports_ms,
            cold_read_ms=read_ms,
            cold_transform_ms=probe_ms,
            cold_kernel_ms=list_ms,
            cold_first_out_ms=spawn_ms + imports_ms + probe_ms + read_ms + list_ms,
            warm_read_ms=0.0,
            warm_transform_ms=warm_check_ms,
            warm_kernel_ms=list_ms,
            warm_first_out_ms=warm_check_ms + list_ms,
            notes="sd-cli probe + cold GGUF read + --list-devices",
        )

    raise ValueError(f"Unknown family: {family}")


# ---------------------------------------------------------------------------
# Worker startup benchmark (dev source vs precompiled .pyc release-style layout)
# ---------------------------------------------------------------------------


def bench_worker_startup(runs: int, work_dir: Path) -> list[dict[str, Any]]:
    env = _base_env(work_dir)
    records: list[dict[str, Any]] = []

    def _run_handshake(
        pythonpath: Path,
        label: str,
        *,
        extra_env: dict[str, str] | None = None,
        py_flags: list[str] | None = None,
    ) -> dict[str, Any]:
        run_env = dict(env, PYTHONPATH=str(pythonpath))
        if extra_env:
            run_env.update(extra_env)
        flags = py_flags or []
        ready_samples = []
        info_samples = []
        for _ in range(runs):
            t0 = time.perf_counter()
            proc = subprocess.Popen(
                [sys.executable, *flags, "-u", "-m", "localsr.worker"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=run_env,
                text=True,
            )
            assert proc.stdin and proc.stdout
            ready_ms = info_ms = 0.0
            try:
                for line in proc.stdout:
                    try:
                        msg = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    t = msg.get("type")
                    if t == "worker_ready":
                        ready_ms = (time.perf_counter() - t0) * 1000.0
                        proc.stdin.write(
                            json.dumps(
                                {
                                    "type": "handshake_request",
                                    "data": {
                                        "client_name": "bench",
                                        "client_version": "0.8.0",
                                        "protocol_version": 1,
                                    },
                                }
                            )
                            + "\n"
                        )
                        proc.stdin.flush()
                    elif t == "engine_info":
                        info_ms = (time.perf_counter() - t0) * 1000.0
                        proc.stdin.write(
                            json.dumps({"type": "shutdown_request", "data": {}}) + "\n"
                        )
                        proc.stdin.flush()
                        break
                proc.wait(timeout=15)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)
            ready_samples.append(ready_ms)
            info_samples.append(info_ms)
        imp = measure_importtime("import localsr.worker.server", run_env)
        return {
            "family": "worker_startup",
            "variant": label,
            "runs": runs,
            "localsr_file": localsr.__file__,
            "worker_ready_median_ms": round(statistics.median(ready_samples), 2),
            "engine_info_median_ms": round(statistics.median(info_samples), 2),
            "importtime": imp,
        }

    records.append(_run_handshake(SRC_ROOT, "source_dev"))

    # Release-style precompiled bytecode tree (-O / optimize=1) vs uncompiled copy
    no_pyc_root = work_dir / "layout_no_pyc" / "src"
    shutil.copytree(
        SRC_ROOT,
        no_pyc_root,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    records.append(
        _run_handshake(no_pyc_root, "no_pyc_copy", extra_env={"PYTHONDONTWRITEBYTECODE": "1"})
    )

    pyc_root = work_dir / "layout_pyc_opt1" / "src"
    shutil.copytree(
        SRC_ROOT,
        pyc_root,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.pyo"),
    )
    compileall.compile_dir(str(pyc_root), optimize=1, quiet=1)
    records.append(_run_handshake(pyc_root, "precompiled_pyc_opt1", py_flags=["-O"]))
    return records


# ---------------------------------------------------------------------------
# Family orchestrator
# ---------------------------------------------------------------------------


IMPORT_STMTS: dict[str, str] = {
    "cnn_coreml": "import localsr.core.inference, localsr.core.coreml_runtime, localsr.core.model_adapter",
    "cnn_mps": "import localsr.core.inference, localsr.core.model_adapter",
    "kandinsky_sr_mlx": "import localsr.image_models.kandinsky_sr.engine, localsr.image_models.kandinsky_sr.mlx_cache, localsr.image_models.kandinsky_sr.mlx_dit",
    "kandinsky_i2i": "import localsr.image_models.kandinsky_i2i.engine",
    "vosr": "import localsr.image_models.vosr.engine",
    "seedvr2_3b_q4": "import os; os.environ['SEEDVR2_OPTIMIZATIONS_LOGGED']='1'; import localsr.video_models.seedvr2.engine as e; e._generation_utils()",
    "flashvsr_mlx": "import localsr.video_models.flashvsr.engine, localsr.video_models.flashvsr.mlx_flashvsr.pipeline",
    "rife": "import localsr.video_models.rife.engine",
    "sd_cpp_edit": "import localsr.core.image_edit",
    "faces": "import localsr.core.faces.model, localsr.core.face_detection",
    "birefnet": "import localsr.image_models.birefnet",
    "raw_denoise": "import localsr.core.raw_denoise, onnxruntime",
}


def _median_phase(samples: list[dict[str, float]]) -> dict[str, float]:
    keys = samples[0].keys()
    return {k: round(statistics.median(s[k] for s in samples), 2) for k in keys}


_SWITCHES_OFF: dict[str, str] = {
    "LOCALSR_VOSR_LIGHT_IMPORTS": "0",
    "LOCALSR_KANDINSKY_LAZY_DIFFUSERS": "0",
    "LOCALSR_SAFETENSORS_COALESCE_MB": "0",
    "LOCALSR_META_INIT_LOAD": "0",
    "LOCALSR_MMAP_WEIGHTS": "0",
    "LOCALSR_COREML_STABLE_KEY": "0",
    "LOCALSR_MLX_FAST_Q8_CONVERT": "0",
    "LOCALSR_FLASHVSR_MLX_CACHE": "0",
    "LOCALSR_SEEDVR2_FAST_LOAD": "0",
    "LOCALSR_PREPARE_WARM_KERNELS": "0",
}

_SWITCHES_ON: dict[str, str] = {
    "LOCALSR_VOSR_LIGHT_IMPORTS": "1",
    "LOCALSR_KANDINSKY_LAZY_DIFFUSERS": "1",
    "LOCALSR_SAFETENSORS_COALESCE_MB": "0",
    "LOCALSR_META_INIT_LOAD": "1",
    "LOCALSR_MMAP_WEIGHTS": "1",
    "LOCALSR_COREML_STABLE_KEY": "1",
    "LOCALSR_MLX_FAST_Q8_CONVERT": "1",
    "LOCALSR_FLASHVSR_MLX_CACHE": "1",
    "LOCALSR_SEEDVR2_FAST_LOAD": "0",
    "LOCALSR_PREPARE_WARM_KERNELS": "1",
}

# Student-t critical values for two-sided 95% CI by df = n - 1.
_T_CRIT_95 = {
    1: 12.706,
    2: 4.303,
    3: 3.182,
    4: 2.776,
    5: 2.571,
    6: 2.447,
    7: 2.365,
    8: 2.306,
    9: 2.262,
}


def _paired_ci95(a_vals: list[float], b_vals: list[float]) -> dict[str, Any]:
    diffs = [b - a for a, b in zip(a_vals, b_vals, strict=True)]
    n = len(diffs)
    mean_d = sum(diffs) / n
    med_a = statistics.median(a_vals)
    med_b = statistics.median(b_vals)
    pct = ((med_b - med_a) / med_a * 100.0) if med_a > 0 else 0.0
    if n < 2:
        return {
            "median_a_ms": round(med_a, 2),
            "median_b_ms": round(med_b, 2),
            "delta_pct": round(pct, 2),
            "mean_diff_ms": round(mean_d, 2),
            "ci95_low_ms": round(mean_d, 2),
            "ci95_high_ms": round(mean_d, 2),
            "excludes_zero": False,
        }
    sd = statistics.stdev(diffs)
    t_val = _T_CRIT_95.get(n - 1, 1.96)
    half = t_val * sd / (n**0.5)
    lo, hi = mean_d - half, mean_d + half
    return {
        "median_a_ms": round(med_a, 2),
        "median_b_ms": round(med_b, 2),
        "delta_pct": round(pct, 2),
        "mean_diff_ms": round(mean_d, 2),
        "ci95_low_ms": round(lo, 2),
        "ci95_high_ms": round(hi, 2),
        "excludes_zero": bool(hi < 0.0 or lo > 0.0),
    }


def _one_round(
    family: str,
    fixture_dir: Path,
    work_dir: Path,
    device: str,
    env: dict[str, str],
    extra: dict[str, Any],
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    cache_root = work_dir / "cache"
    if cache_root.exists():
        shutil.rmtree(cache_root, ignore_errors=True)
    for p in list(fixture_dir.glob("*.mlx-convrot-q8.*")):
        p.unlink(missing_ok=True)
    for p in list(fixture_dir.glob(".flashvsr-v1_1-mlx-*")):
        p.unlink(missing_ok=True)
    for p in list(fixture_dir.iterdir()):
        if p.is_file() and not p.name.startswith("."):
            drop_page_cache(p)
    res_first = _run_child_probe(family, "first_ever", fixture_dir, device, env, extra)

    has_mlx_cache = any(fixture_dir.glob("*.mlx-convrot-q8.safetensors"))
    has_flash_cache = (fixture_dir / ".flashvsr-v1_1-mlx-bf16.safetensors").is_file()
    for p in list(fixture_dir.iterdir()):
        if not p.is_file():
            continue
        if p.name == ".flashvsr-v1_1-mlx-bf16.safetensors":
            drop_page_cache(p)
            continue
        if p.name.startswith("."):
            continue
        if has_mlx_cache and p.suffix == ".gguf":
            continue
        if has_flash_cache:
            continue
        drop_page_cache(p)
    if cache_root.exists():
        drop_page_cache(cache_root)
    res_cold = _run_child_probe(family, "cold_prepared", fixture_dir, device, env, extra)
    return res_first["cold"], res_cold["cold"], res_cold["warm"]


def bench_family_ab(
    family: str,
    runs: int,
    scale: str,
    device: str,
    sd_cli: Path | None,
    top_n: int,
) -> dict[str, Any]:
    """Interleaved ABABAB cold-start comparison (switches OFF vs ON) at matching thermal state."""
    with tempfile.TemporaryDirectory(prefix=f"localsr-ab-{family}-") as tmp:
        work_dir = Path(tmp)
        fixture_dir = work_dir / "weights"
        fixture_dir.mkdir(parents=True, exist_ok=True)
        env_a = dict(_base_env(work_dir), **_SWITCHES_OFF)
        env_b = dict(_base_env(work_dir), **_SWITCHES_ON)

        if family in ("kandinsky_sr_mlx", "flashvsr_mlx"):
            try:
                import mlx.core  # noqa: F401
            except ImportError:
                return {"family": family, "skipped": "mlx not installed on this platform"}
        if family == "cnn_coreml" and sys.platform != "darwin":
            return {"family": family, "skipped": "Core ML is macOS Apple Silicon only"}

        prep_map = {
            "cnn_coreml": lambda: _prep_cnn_coreml(fixture_dir, scale),
            "cnn_mps": lambda: _prep_cnn_mps(fixture_dir, scale),
            "rife": lambda: _prep_rife(fixture_dir, scale),
            "faces": lambda: _prep_faces(fixture_dir, scale),
            "birefnet": lambda: _prep_birefnet(fixture_dir, scale),
            "raw_denoise": lambda: _prep_raw_denoise(fixture_dir, scale),
            "kandinsky_sr_mlx": lambda: _prep_kandinsky_sr_mlx(fixture_dir, scale),
            "kandinsky_i2i": lambda: _prep_kandinsky_i2i(fixture_dir, scale),
            "vosr": lambda: _prep_vosr(fixture_dir, scale),
            "seedvr2_3b_q4": lambda: _prep_seedvr2_3b_q4(fixture_dir, scale),
            "flashvsr_mlx": lambda: _prep_flashvsr_mlx(fixture_dir, scale),
            "sd_cpp_edit": lambda: _prep_sd_cpp_edit(fixture_dir, scale, sd_cli),
        }
        extra = prep_map[family]()
        if "skipped" in extra:
            return {"family": family, "skipped": extra["skipped"]}

        imp_a = measure_importtime(IMPORT_STMTS[family], env_a, top_n=top_n)
        imp_b = measure_importtime(IMPORT_STMTS[family], env_b, top_n=top_n)

        a_first, a_cold, a_warm = [], [], []
        b_first, b_cold, b_warm = [], [], []
        for idx in range(runs):
            if idx % 2 == 0:
                f_a, c_a, w_a = _one_round(family, fixture_dir, work_dir, device, env_a, extra)
                f_b, c_b, w_b = _one_round(family, fixture_dir, work_dir, device, env_b, extra)
            else:
                f_b, c_b, w_b = _one_round(family, fixture_dir, work_dir, device, env_b, extra)
                f_a, c_a, w_a = _one_round(family, fixture_dir, work_dir, device, env_a, extra)
            a_first.append(f_a)
            a_cold.append(c_a)
            a_warm.append(w_a)
            b_first.append(f_b)
            b_cold.append(c_b)
            b_warm.append(w_b)

        return {
            "mode": "ab",
            "family": family,
            "device": device,
            "platform": f"{platform.system()} {platform.machine()}",
            "localsr_file": localsr.__file__,
            "scale_mode": extra.get("scale_mode", "full"),
            "bench_size_mb": extra.get("bench_size_mb", 0.0),
            "real_size_mb": REAL_SIZES_MIB.get(family, 0.0),
            "runs": runs,
            "before": {
                "cold_prepared_median": _median_phase(a_cold),
                "warm_median": _median_phase(a_warm),
                "first_ever_median": _median_phase(a_first),
                "importtime_self_ms": imp_a["total_import_ms"],
            },
            "after": {
                "cold_prepared_median": _median_phase(b_cold),
                "warm_median": _median_phase(b_warm),
                "first_ever_median": _median_phase(b_first),
                "importtime_self_ms": imp_b["total_import_ms"],
            },
            "ci95": {
                "cold_prepared_first_output": _paired_ci95(
                    [r["first_output_ms"] for r in a_cold],
                    [r["first_output_ms"] for r in b_cold],
                ),
                "first_ever_first_output": _paired_ci95(
                    [r["first_output_ms"] for r in a_first],
                    [r["first_output_ms"] for r in b_first],
                ),
                "warm_first_output": _paired_ci95(
                    [r["first_output_ms"] for r in a_warm],
                    [r["first_output_ms"] for r in b_warm],
                ),
            },
            "before_runs": {"cold_prepared": a_cold, "warm": a_warm, "first_ever": a_first},
            "after_runs": {"cold_prepared": b_cold, "warm": b_warm, "first_ever": b_first},
        }


def bench_family(
    family: str,
    runs: int,
    scale: str,
    device: str,
    sd_cli: Path | None,
    top_n: int,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix=f"localsr-cold-{family}-") as tmp:
        work_dir = Path(tmp)
        fixture_dir = work_dir / "weights"
        fixture_dir.mkdir(parents=True, exist_ok=True)
        env = _base_env(work_dir)

        if family == "kandinsky_sr_mlx" or family == "flashvsr_mlx":
            try:
                import mlx.core  # noqa: F401
            except ImportError:
                return {"family": family, "skipped": "mlx not installed on this platform"}
        if family == "cnn_coreml" and sys.platform != "darwin":
            return {"family": family, "skipped": "Core ML is macOS Apple Silicon only"}

        prep_map = {
            "cnn_coreml": lambda: _prep_cnn_coreml(fixture_dir, scale),
            "cnn_mps": lambda: _prep_cnn_mps(fixture_dir, scale),
            "rife": lambda: _prep_rife(fixture_dir, scale),
            "faces": lambda: _prep_faces(fixture_dir, scale),
            "birefnet": lambda: _prep_birefnet(fixture_dir, scale),
            "raw_denoise": lambda: _prep_raw_denoise(fixture_dir, scale),
            "kandinsky_sr_mlx": lambda: _prep_kandinsky_sr_mlx(fixture_dir, scale),
            "kandinsky_i2i": lambda: _prep_kandinsky_i2i(fixture_dir, scale),
            "vosr": lambda: _prep_vosr(fixture_dir, scale),
            "seedvr2_3b_q4": lambda: _prep_seedvr2_3b_q4(fixture_dir, scale),
            "flashvsr_mlx": lambda: _prep_flashvsr_mlx(fixture_dir, scale),
            "sd_cpp_edit": lambda: _prep_sd_cpp_edit(fixture_dir, scale, sd_cli),
        }
        extra = prep_map[family]()
        if "skipped" in extra:
            return {"family": family, "skipped": extra["skipped"]}

        imp = measure_importtime(IMPORT_STMTS[family], env, top_n=top_n)

        first_ever_runs = []
        cold_prepared_runs = []
        warm_runs = []

        for _r in range(runs):
            # (c) first_ever: wipe all one-time caches + drop page cache of all weight files
            cache_root = work_dir / "cache"
            if cache_root.exists():
                shutil.rmtree(cache_root, ignore_errors=True)
            for p in list(fixture_dir.glob("*.mlx-convrot-q8.*")):
                p.unlink(missing_ok=True)
            for p in list(fixture_dir.glob(".flashvsr-v1_1-mlx-*")):
                p.unlink(missing_ok=True)
            for p in list(fixture_dir.iterdir()):
                if p.is_file() and not p.name.startswith("."):
                    drop_page_cache(p)
            res_first = _run_child_probe(family, "first_ever", fixture_dir, device, env, extra)
            first_ever_runs.append(res_first["cold"])

            # (a) cold_prepared: keep one-time caches on disk, drop page cache of caches & weights
            # without changing the source GGUF's inode (which mlx_cache keys its fingerprint on).
            has_mlx_cache = any(fixture_dir.glob("*.mlx-convrot-q8.safetensors"))
            has_flash_cache = (fixture_dir / ".flashvsr-v1_1-mlx-bf16.safetensors").is_file()
            for p in list(fixture_dir.iterdir()):
                if not p.is_file():
                    continue
                if p.name == ".flashvsr-v1_1-mlx-bf16.safetensors":
                    drop_page_cache(p)
                    continue
                if p.name.startswith("."):
                    continue
                if has_mlx_cache and p.suffix == ".gguf":
                    continue
                if has_flash_cache:
                    continue
                drop_page_cache(p)
            if cache_root.exists():
                drop_page_cache(cache_root)
            res_cold = _run_child_probe(family, "cold_prepared", fixture_dir, device, env, extra)
            cold_prepared_runs.append(res_cold["cold"])
            warm_runs.append(res_cold["warm"])

        return {
            "family": family,
            "device": device,
            "platform": f"{platform.system()} {platform.machine()}",
            "localsr_file": localsr.__file__,
            "scale_mode": extra.get("scale_mode", "full"),
            "bench_size_mb": extra.get("bench_size_mb", 0.0),
            "real_size_mb": REAL_SIZES_MIB.get(family, 0.0),
            "runs": runs,
            "cold_prepared_median": _median_phase(cold_prepared_runs),
            "warm_median": _median_phase(warm_runs),
            "first_ever_median": _median_phase(first_ever_runs),
            "cold_prepared_runs": cold_prepared_runs,
            "warm_runs": warm_runs,
            "first_ever_runs": first_ever_runs,
            "importtime": imp,
        }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--_child", help=argparse.SUPPRESS)
    parser.add_argument("--families", default="all", help="Comma-separated families or 'all'")
    parser.add_argument("--runs", type=int, default=3, help="Runs per scenario (median reported)")
    parser.add_argument("--scale", choices=("auto", "full", "fit-disk"), default="auto")
    parser.add_argument("--device", choices=("auto", "mps", "cuda", "cpu"), default="auto")
    parser.add_argument("--sd-cli", type=Path, default=None, help="Path to sd-cli binary")
    parser.add_argument("--output", type=Path, default=None, help="Path to write JSONL output")
    parser.add_argument("--importtime-top", type=int, default=30)
    parser.add_argument(
        "--ab",
        action="store_true",
        help="Run interleaved A/B (152 switches OFF vs ON) and emit 95% CI summaries",
    )
    args = parser.parse_args()

    if args._child:
        result = _child_run(json.loads(args._child))
        print("RESULT_JSON:" + json.dumps(result), flush=True)
        return 0

    device = _detect_device(args.device)
    sd_cli = _find_sd_cli(args.sd_cli)
    selected = (
        list(ALL_FAMILIES)
        if args.families == "all"
        else [f.strip() for f in args.families.split(",") if f.strip()]
    )

    out_fp = args.output.open("a", encoding="utf-8") if args.output else None
    try:
        for fam in selected:
            print(
                f"[bench_cold_start] Measuring {fam} (runs={args.runs}, device={device}, scale={args.scale})...",
                flush=True,
            )
            if fam == "worker_startup":
                with tempfile.TemporaryDirectory(prefix="localsr-cold-worker-") as tmp:
                    recs = bench_worker_startup(args.runs, Path(tmp))
                for rec in recs:
                    line = json.dumps(rec)
                    if out_fp:
                        out_fp.write(line + "\n")
                        out_fp.flush()
                    print(
                        f"  worker_startup[{rec['variant']}]: ready={rec['worker_ready_median_ms']}ms, "
                        f"handshake={rec['engine_info_median_ms']}ms, imports={rec['importtime']['total_import_ms']}ms",
                        flush=True,
                    )
                continue

            try:
                if args.ab:
                    rec = bench_family_ab(
                        fam, args.runs, args.scale, device, sd_cli, args.importtime_top
                    )
                else:
                    rec = bench_family(
                        fam, args.runs, args.scale, device, sd_cli, args.importtime_top
                    )
            except Exception as exc:  # noqa: BLE001
                rec = {"family": fam, "error": str(exc)}
                print(f"  {fam}: ERROR ({exc})", flush=True)
            line = json.dumps(rec)
            if out_fp:
                out_fp.write(line + "\n")
                out_fp.flush()
            if "error" in rec:
                continue
            if "skipped" in rec:
                print(f"  {fam}: SKIPPED ({rec['skipped']})", flush=True)
            elif args.ab:
                ci_c = rec["ci95"]["cold_prepared_first_output"]
                ci_f = rec["ci95"]["first_ever_first_output"]
                print(
                    f"  AB {fam} ({rec['scale_mode']}): "
                    f"(a) {ci_c['median_a_ms']} -> {ci_c['median_b_ms']}ms ({ci_c['delta_pct']:+.1f}%, CI95 [{ci_c['ci95_low_ms']}, {ci_c['ci95_high_ms']}]) | "
                    f"(c) {ci_f['median_a_ms']} -> {ci_f['median_b_ms']}ms ({ci_f['delta_pct']:+.1f}%, CI95 [{ci_f['ci95_low_ms']}, {ci_f['ci95_high_ms']}])",
                    flush=True,
                )
            else:
                a = rec["cold_prepared_median"]
                b = rec["warm_median"]
                c = rec["first_ever_median"]
                print(
                    f"  {fam} ({rec['scale_mode']}, {rec['bench_size_mb']} MB): "
                    f"(a) cold_prepared={a['first_output_ms']}ms | "
                    f"(b) warm={b['first_output_ms']}ms | "
                    f"(c) first_ever={c['first_output_ms']}ms | peak={c['peak_rss_mb']}MB",
                    flush=True,
                )
    finally:
        if out_fp:
            out_fp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
