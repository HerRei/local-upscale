"""NVIDIA CUDA tracing backend: Kineto (default) or bounded nsys CLI + SQLite parser."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

if __package__ in (None, ""):
    _repo = Path(__file__).resolve().parents[3]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))
    __package__ = "scripts.trace.backends"

from ..schema import TraceSummary, write_perfetto_trace, write_summary
from ..summarize import summarize_nsys_sqlite
from ..workload import (
    REPO_ROOT,
    PhaseHooks,
    install_audit_hook,
    redirect_cache_env,
    run_bounded_workload,
    validate_out_dir,
)
from .torch_kineto import run_kineto_backend


def probe_nvidia_counter_permission() -> bool:
    """Return True when non-admin CUPTI GPU performance counters appear permitted."""
    if sys.platform == "win32":
        try:
            import winreg  # type: ignore[import-not-found]

            key = winreg.OpenKey(
                winreg.HKEY_LOCAL_MACHINE,
                r"SYSTEM\CurrentControlSet\Services\nvlddmkm\Global\NVTweak",
            )
            val, _ = winreg.QueryValueEx(key, "RmProfilingAdminOnly")
            return int(val) == 0
        except OSError:
            return False
    if sys.platform == "linux":
        params = Path("/proc/driver/nvidia/params")
        if params.is_file():
            txt = params.read_text(encoding="utf-8", errors="replace")
            if "RmProfilingAdminOnly: 0" in txt or "RestrictProfilingToAdminUsers: 0" in txt:
                return True
            if "RmProfilingAdminOnly: 1" in txt or "RestrictProfilingToAdminUsers: 1" in txt:
                return False
        return os.geteuid() == 0 if hasattr(os, "geteuid") else False
    return False


def _execute_nsys_child(args: argparse.Namespace) -> int:
    out_dir = validate_out_dir(args.out)
    redirect_cache_env(out_dir)
    install_audit_hook()

    import torch

    nvtx_ok = hasattr(torch.cuda, "nvtx")
    window_pushed = False

    def on_warmup_complete() -> None:
        nonlocal window_pushed
        if nvtx_ok:
            torch.cuda.nvtx.range_push("localsr_window")
            window_pushed = True

    def on_tile_begin(idx: int, detail: str) -> None:
        if nvtx_ok:
            torch.cuda.nvtx.range_push(detail)

    def on_tile_end(_idx: int) -> None:
        if nvtx_ok:
            torch.cuda.nvtx.range_pop()

    def on_phase_begin(phase: str, detail: str) -> None:
        if nvtx_ok:
            torch.cuda.nvtx.range_push(f"{phase}|{detail}")

    def on_phase_end(_phase: str) -> None:
        if nvtx_ok:
            torch.cuda.nvtx.range_pop()

    def on_job_end() -> None:
        if nvtx_ok and window_pushed:
            torch.cuda.nvtx.range_pop()

    res = run_bounded_workload(
        out_dir=out_dir,
        model_arg=args.model,
        device_str=args.device,
        precision_str=args.precision,
        tile_size=args.tile,
        halo=args.halo,
        wait_tiles=args.wait_tiles,
        warmup_tiles=0,
        active_tiles=args.active_tiles,
        image_path=args.image,
        hooks=PhaseHooks(
            on_warmup_complete=on_warmup_complete,
            on_tile_begin=on_tile_begin,
            on_tile_end=on_tile_end,
            on_phase_begin=on_phase_begin,
            on_phase_end=on_phase_end,
            on_job_end=on_job_end,
        ),
    )
    peak_vram = (
        round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
        if torch.cuda.is_available()
        else None
    )
    (out_dir / "raw" / "nsys_child.json").write_text(
        json.dumps(
            {
                "model_name": res.model_name,
                "active_tiles": res.active_tiles,
                "tile_wall_ms": res.tile_wall_ms,
                "peak_vram_mb": peak_vram,
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return 0


def run_nvidia_backend(
    *,
    out_dir: Path,
    device_str: str = "cuda:0",
    model_arg: str = "synthetic-span",
    precision: str = "fp16",
    tile_size: int = 256,
    halo: int = 16,
    wait_tiles: int = 2,
    active_tiles: int = 8,
    image_path: Path | None = None,
    use_nsys: bool = False,
    keep_raw: bool = False,
) -> TraceSummary:
    """Run CUDA Kineto (default) or bounded ``nsys profile`` + SQLite export."""
    if not use_nsys:
        return run_kineto_backend(
            out_dir=out_dir,
            backend="cuda",
            device_str=device_str,
            model_arg=model_arg,
            precision=precision,
            tile_size=tile_size,
            halo=halo,
            wait_tiles=wait_tiles,
            warmup_tiles=1,
            active_tiles=active_tiles,
            image_path=image_path,
            keep_raw=keep_raw,
        )

    nsys = shutil.which("nsys")
    if not nsys:
        raise RuntimeError("nsys CLI not found in PATH")

    raw_base = out_dir / "raw" / "capture"
    nsys_rep = raw_base.with_suffix(".nsys-rep")
    sqlite_path = raw_base.with_suffix(".sqlite")
    nsys_rep.unlink(missing_ok=True)
    sqlite_path.unlink(missing_ok=True)

    nsys_cmd = [
        nsys,
        "profile",
        "--trace=cuda,nvtx",
        "--capture-range=nvtx",
        "--nvtx-capture=localsr_window",
        "--capture-range-end=stop",
        "--duration=20",
        "--force-overwrite=true",
        "-o",
        str(raw_base),
    ]
    if probe_nvidia_counter_permission():
        nsys_cmd.append("--gpu-metrics-devices=0")

    nsys_cmd.extend(
        [
            sys.executable,
            str(Path(__file__).resolve()),
            "--child",
            "--out",
            str(out_dir),
            "--device",
            device_str,
            "--model",
            model_arg,
            "--precision",
            precision,
            "--tile",
            str(tile_size),
            "--halo",
            str(halo),
            "--wait-tiles",
            str(wait_tiles),
            "--active-tiles",
            str(active_tiles),
        ]
    )
    if image_path is not None:
        nsys_cmd.extend(["--image", str(image_path)])

    env = os.environ.copy()
    env["PYTHONPATH"] = f"{REPO_ROOT}:{REPO_ROOT / 'src'}"
    if sys.platform == "win32":
        env["CUDA_INJECTION_SHM_ALLOWED"] = "TRUE"

    proc = subprocess.run(nsys_cmd, env=env, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(f"nsys profile exited with {proc.returncode}: {proc.stderr[-600:]}")

    exp = subprocess.run(
        [
            nsys,
            "export",
            "--type",
            "sqlite",
            "--force-overwrite=true",
            "-o",
            str(sqlite_path),
            str(nsys_rep),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if exp.returncode != 0:
        raise RuntimeError(f"nsys export failed ({exp.returncode}): {exp.stderr[-600:]}")

    child_meta_path = out_dir / "raw" / "nsys_child.json"
    child_meta = (
        json.loads(child_meta_path.read_text(encoding="utf-8")) if child_meta_path.is_file() else {}
    )
    plat = "windows-cuda" if sys.platform == "win32" else "linux-cuda"
    summary, pf_events = summarize_nsys_sqlite(
        sqlite_path,
        platform=plat,
        backend="nvidia-nsys-cuda",
        model=child_meta.get("model_name", model_arg),
        tiles=child_meta.get("active_tiles", active_tiles),
        memory_peak_mb=child_meta.get("peak_vram_mb"),
    )
    summary.tile_wall_ms = child_meta.get("tile_wall_ms", {})
    trace_gz_mb = write_perfetto_trace(out_dir / "trace.json.gz", pf_events)
    raw_mb = round(
        ((nsys_rep.stat().st_size if nsys_rep.is_file() else 0) + sqlite_path.stat().st_size)
        / (1024 * 1024),
        2,
    )
    summary.artifact_sizes_mb = {"raw_nsys_mb": raw_mb, "trace_json_gz_mb": trace_gz_mb}
    if not keep_raw:
        nsys_rep.unlink(missing_ok=True)
        sqlite_path.unlink(missing_ok=True)
    write_summary(out_dir, summary)
    return summary


def _child_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--model", required=True)
    parser.add_argument("--precision", default="fp16")
    parser.add_argument("--tile", type=int, default=256)
    parser.add_argument("--halo", type=int, default=16)
    parser.add_argument("--wait-tiles", type=int, default=2)
    parser.add_argument("--active-tiles", type=int, default=8)
    parser.add_argument("--image", type=Path, default=None)
    return _execute_nsys_child(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(_child_main())
