"""AMD ROCm tracing backend: 10 Hz sysfs/KFD telemetry sidecar, Kineto, and optional rocprofv3."""

from __future__ import annotations

import argparse
import csv
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _repo = Path(__file__).resolve().parents[3]
    if str(_repo) not in sys.path:
        sys.path.insert(0, str(_repo))
    __package__ = "scripts.trace.backends"

from ..schema import TraceSummary, write_perfetto_trace, write_summary
from ..summarize import _parse_telemetry_csv, summarize_rocprofv3
from ..workload import (
    REPO_ROOT,
    PhaseHooks,
    install_audit_hook,
    redirect_cache_env,
    run_bounded_workload,
    validate_out_dir,
)
from .torch_kineto import run_kineto_backend


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _read_int(path: Path) -> int | None:
    txt = _read_text(path)
    if not txt:
        return None
    try:
        return int(txt)
    except ValueError:
        return None


def parse_gpu_metrics_v1_3(blob: bytes) -> dict[str, Any]:
    """Decode AMD ``gpu_metrics`` binary v1.3 struct into scalar fields."""
    if len(blob) < 120 or blob[2] != 1 or blob[3] != 3:
        fmt = f"{blob[2]}.{blob[3]}" if len(blob) > 3 else "?"
        return {"gm_fmt": fmt}
    t = struct.unpack_from("<6H3HH", blob, 4)
    energy, _sysclk = struct.unpack_from("<QQ", blob, 24)
    avg = struct.unpack_from("<7H", blob, 40)
    cur = struct.unpack_from("<7H", blob, 54)
    (throttle,) = struct.unpack_from("<I", blob, 68)
    fan, lw, ls = struct.unpack_from("<3H", blob, 72)
    gfx_acc, mem_acc = struct.unpack_from("<II", blob, 80)
    v = struct.unpack_from("<3H", blob, 104)
    (indep,) = struct.unpack_from("<Q", blob, 112)
    return {
        "gm_t_edge": t[0],
        "gm_t_hot": t[1],
        "gm_t_mem": t[2],
        "gm_gfx_act": t[6],
        "gm_umc_act": t[7],
        "gm_power_w": t[9],
        "gm_energy": energy,
        "gm_avg_gfxclk": avg[0],
        "gm_avg_socclk": avg[1],
        "gm_avg_uclk": avg[2],
        "gm_cur_gfxclk": cur[0],
        "gm_cur_uclk": cur[2],
        "gm_throttle": throttle,
        "gm_indep_throttle": indep,
        "gm_fan": fan,
        "gm_pcie_w": lw,
        "gm_pcie_speed": ls,
        "gm_gfx_acc": gfx_acc,
        "gm_mem_acc": mem_acc,
        "gm_v_gfx": v[1],
        "gm_v_mem": v[2],
    }


def discover_amd_gpu(
    device_index: int = 0,
    *,
    sys_class_drm: Path = Path("/sys/class/drm"),
    sys_class_kfd: Path = Path("/sys/class/kfd"),
) -> tuple[Path | None, str | None]:
    """Locate AMD DRM ``card*/device`` dir and matching KFD GPU ID."""
    cards: list[Path] = []
    if sys_class_drm.is_dir():
        for card in sorted(sys_class_drm.glob("card[0-9]*")):
            dev = card / "device"
            if (dev / "gpu_busy_percent").is_file() or (dev / "vendor").is_file():
                vendor = _read_text(dev / "vendor")
                if not vendor or vendor == "0x1002":
                    cards.append(dev)
    card_dev = cards[device_index] if device_index < len(cards) else (cards[0] if cards else None)

    kfd_id: str | None = None
    topo_nodes = sys_class_kfd / "kfd" / "topology" / "nodes"
    if topo_nodes.is_dir():
        gpu_ids: list[str] = []
        for node in sorted(topo_nodes.iterdir()):
            gid = _read_text(node / "gpu_id")
            if gid and gid != "0":
                gpu_ids.append(gid)
        if device_index < len(gpu_ids):
            kfd_id = gpu_ids[device_index]
        elif gpu_ids:
            kfd_id = gpu_ids[0]
    return card_dev, kfd_id


class SysfsTelemetryCollector:
    """10 Hz non-root AMD sysfs, gpu_metrics v1.3, and KFD per-PID VRAM collector."""

    FIELDS = [
        "t",
        "busy",
        "mem_busy",
        "vram_used_mb",
        "power_avg_w",
        "temp_edge_c",
        "temp_junction_c",
        "temp_mem_c",
        "sclk_mhz",
        "mclk_mhz",
        "fan_rpm",
        "kfd_vram",
        "gm_t_edge",
        "gm_t_hot",
        "gm_t_mem",
        "gm_gfx_act",
        "gm_umc_act",
        "gm_power_w",
        "gm_energy",
        "gm_avg_gfxclk",
        "gm_avg_socclk",
        "gm_avg_uclk",
        "gm_cur_gfxclk",
        "gm_cur_uclk",
        "gm_throttle",
        "gm_indep_throttle",
        "gm_fan",
        "gm_pcie_w",
        "gm_pcie_speed",
        "gm_gfx_acc",
        "gm_mem_acc",
        "gm_v_gfx",
        "gm_v_mem",
        "gm_fmt",
    ]

    def __init__(
        self,
        card_dev: Path,
        out_csv: Path,
        *,
        kfd_gpu_id: str | None = None,
        sys_class_kfd: Path = Path("/sys/class/kfd"),
        proc_root: Path = Path("/proc"),
        hz: float = 10.0,
    ) -> None:
        self.card_dev = card_dev
        self.out_csv = out_csv
        self.kfd_gpu_id = kfd_gpu_id
        self.sys_class_kfd = sys_class_kfd
        self.proc_root = proc_root
        self.hz = hz
        hwmons = (
            sorted((card_dev / "hwmon").glob("hwmon*")) if (card_dev / "hwmon").is_dir() else []
        )
        self.hwmon = hwmons[0] if hwmons else None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def _kfd_vram(self) -> str:
        if not self.kfd_gpu_id:
            return ""
        proc_dir = self.sys_class_kfd / "kfd" / "proc"
        if not proc_dir.is_dir():
            return ""
        parts: list[str] = []
        for p in sorted(proc_dir.glob(f"*/vram_{self.kfd_gpu_id}")):
            v = _read_int(p)
            if v is None or v <= 0:
                continue
            pid = p.parent.name
            comm = _read_text(self.proc_root / pid / "comm") or "?"
            parts.append(f"{pid}:{comm}:{v // (1024 * 1024)}")
        return " ".join(parts)

    def sample_once(self, *, include_kfd: bool = True) -> dict[str, Any]:
        """Read a single sysfs + hwmon + gpu_metrics + KFD snapshot."""
        now = time.time()
        vram_bytes = _read_int(self.card_dev / "mem_info_vram_used")
        row: dict[str, Any] = {
            "t": f"{now:.3f}",
            "busy": _read_int(self.card_dev / "gpu_busy_percent") or "",
            "mem_busy": _read_int(self.card_dev / "mem_busy_percent") or "",
            "vram_used_mb": (vram_bytes // (1024 * 1024)) if vram_bytes is not None else "",
            "kfd_vram": self._kfd_vram() if include_kfd else "",
        }
        if self.hwmon is not None:
            pwr = _read_int(self.hwmon / "power1_average")
            if pwr is None:
                pwr = _read_int(self.hwmon / "power1_input")
            t1 = _read_int(self.hwmon / "temp1_input")
            t2 = _read_int(self.hwmon / "temp2_input")
            t3 = _read_int(self.hwmon / "temp3_input")
            f1 = _read_int(self.hwmon / "freq1_input")
            f2 = _read_int(self.hwmon / "freq2_input")
            fan = _read_int(self.hwmon / "fan1_input")
            row.update(
                {
                    "power_avg_w": round(pwr / 1e6, 2) if pwr is not None else "",
                    "temp_edge_c": round(t1 / 1e3, 1) if t1 is not None else "",
                    "temp_junction_c": round(t2 / 1e3, 1) if t2 is not None else "",
                    "temp_mem_c": round(t3 / 1e3, 1) if t3 is not None else "",
                    "sclk_mhz": round(f1 / 1e6, 1) if f1 is not None else "",
                    "mclk_mhz": round(f2 / 1e6, 1) if f2 is not None else "",
                    "fan_rpm": fan if fan is not None else "",
                }
            )
        gm_path = self.card_dev / "gpu_metrics"
        if gm_path.is_file():
            try:
                row.update(parse_gpu_metrics_v1_3(gm_path.read_bytes()))
            except OSError:
                pass
        return row

    def start(self) -> None:
        self.out_csv.parent.mkdir(parents=True, exist_ok=True)
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self) -> None:
        period = 1.0 / max(1.0, self.hz)
        step = max(1, int(self.hz))
        n = 0
        nxt = time.perf_counter()
        last_kfd = ""
        with self.out_csv.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=self.FIELDS)
            writer.writeheader()
            while not self._stop.is_set():
                if n % step == 0:
                    last_kfd = self._kfd_vram()
                row = self.sample_once(include_kfd=False)
                row["kfd_vram"] = last_kfd
                writer.writerow({k: row.get(k, "") for k in self.FIELDS})
                n += 1
                if n % 25 == 0:
                    handle.flush()
                nxt += period
                self._stop.wait(max(0.0, nxt - time.perf_counter()))

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None


def check_rocprofv3_preflight(torch_hip_version: str | None = None) -> dict[str, Any]:
    """Verify rocprofv3 availability, ``--doctor`` health, and ROCm major.minor match."""
    exe = shutil.which("rocprofv3")
    if not exe:
        raise RuntimeError("rocprofv3 not found in PATH")
    ver_out = subprocess.run([exe, "--version"], capture_output=True, text=True, check=False)
    ver_text = (ver_out.stdout + ver_out.stderr).strip()
    doc_out = subprocess.run([exe, "--doctor"], capture_output=True, text=True, check=False)
    if doc_out.returncode != 0:
        raise RuntimeError(f"rocprofv3 --doctor failed ({doc_out.returncode}): {doc_out.stderr}")

    if torch_hip_version:
        hip_mm = ".".join(torch_hip_version.split(".")[:2])
        m = re.search(r"(\d+\.\d+)", ver_text)
        if m and hip_mm and m.group(1) != hip_mm:
            # rocprofv3 ships its own rocprofiler-sdk version (e.g. 1.x), while rocm_sdk_core
            # carries the ROCm version in its path; warn on mismatch if ROCm version is present.
            rocm_m = re.search(r"rocm[-/]?(\d+\.\d+)", ver_text, re.IGNORECASE)
            if rocm_m and rocm_m.group(1) != hip_mm:
                raise RuntimeError(
                    f"rocprofv3 ROCm {rocm_m.group(1)} mismatches torch.version.hip {torch_hip_version}; "
                    "match versions to avoid ROCPROFILER_STATUS_ERROR_CONFIGURATION_LOCKED (code 16)."
                )
    return {"rocprofv3": exe, "version": ver_text}


def _execute_rocprof_child(args: argparse.Namespace) -> int:
    out_dir = validate_out_dir(args.out)
    redirect_cache_env(out_dir)
    install_audit_hook()

    import torch

    nvtx_ok = hasattr(torch.cuda, "nvtx")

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

    # Kineto torch.profiler is intentionally OFF under rocprofv3 to avoid error code 16.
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
            on_tile_begin=on_tile_begin,
            on_tile_end=on_tile_end,
            on_phase_begin=on_phase_begin,
            on_phase_end=on_phase_end,
        ),
    )
    peak_vram = (
        round(torch.cuda.max_memory_allocated() / (1024 * 1024), 1)
        if torch.cuda.is_available()
        else None
    )
    meta = {
        "model_name": res.model_name,
        "active_tiles": res.active_tiles,
        "tile_wall_ms": res.tile_wall_ms,
        "peak_vram_mb": peak_vram,
    }
    (out_dir / "raw" / "rocprof_child.json").write_text(
        json.dumps(meta, indent=2), encoding="utf-8"
    )
    return 0


def run_rocm_backend(
    *,
    out_dir: Path,
    device_str: str = "cuda:0",
    model_arg: str = "synthetic-span",
    precision: str = "fp32",
    tile_size: int = 256,
    halo: int = 16,
    wait_tiles: int = 2,
    active_tiles: int = 8,
    image_path: Path | None = None,
    use_rocprofv3: bool = False,
    keep_raw: bool = False,
) -> TraceSummary:
    """Run ROCm Kineto (default) or version-matched rocprofv3, plus 10 Hz sysfs/KFD telemetry."""
    dev_idx = 0
    if ":" in device_str:
        try:
            dev_idx = int(device_str.split(":", 1)[1])
        except ValueError:
            dev_idx = 0

    card_dev, kfd_id = discover_amd_gpu(dev_idx)
    telemetry_csv = out_dir / "telemetry.csv"
    collector = (
        SysfsTelemetryCollector(card_dev, telemetry_csv, kfd_gpu_id=kfd_id)
        if card_dev is not None
        else None
    )

    if not use_rocprofv3:
        if collector is not None:
            collector.start()
        try:
            summary = run_kineto_backend(
                out_dir=out_dir,
                backend="rocm",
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
                platform_label="linux-rocm",
            )
        finally:
            if collector is not None:
                collector.stop()
        if telemetry_csv.is_file():
            tel = _parse_telemetry_csv(telemetry_csv)
            summary.extra["telemetry"] = tel
            if tel.get("vram_peak_mb") is not None:
                summary.memory_peak["sysfs_vram_mb"] = tel["vram_peak_mb"]
            write_summary(out_dir, summary)
        return summary

    import torch

    check_rocprofv3_preflight(getattr(torch.version, "hip", None))
    rocprof_dir = out_dir / "raw" / "rocprof"
    rocprof_dir.mkdir(parents=True, exist_ok=True)
    cmd = [
        "rocprofv3",
        "--kernel-trace",
        "--memory-copy-trace",
        "--hip-trace",
        "--marker-trace",
        "--stats",
        "--output-format",
        "pftrace",
        "csv",
        "-d",
        str(rocprof_dir),
        "--",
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
    if image_path is not None:
        cmd.extend(["--image", str(image_path)])

    env = os.environ.copy()
    env["PYTHONPATH"] = f"{REPO_ROOT}:{REPO_ROOT / 'src'}"
    if collector is not None:
        collector.start()
    try:
        proc = subprocess.run(cmd, env=env, capture_output=True, text=True, check=False)
    finally:
        if collector is not None:
            collector.stop()

    if proc.returncode != 0:
        raise RuntimeError(f"rocprofv3 exited with {proc.returncode}: {proc.stderr[-600:]}")

    import json

    child_meta_path = out_dir / "raw" / "rocprof_child.json"
    child_meta = (
        json.loads(child_meta_path.read_text(encoding="utf-8")) if child_meta_path.is_file() else {}
    )
    summary, pf_events = summarize_rocprofv3(
        rocprof_dir,
        platform="linux-rocm",
        backend="rocprofv3-rocm",
        model=child_meta.get("model_name", model_arg),
        tiles=child_meta.get("active_tiles", active_tiles),
        telemetry_csv=telemetry_csv if telemetry_csv.is_file() else None,
        memory_peak_mb=child_meta.get("peak_vram_mb"),
    )
    summary.tile_wall_ms = child_meta.get("tile_wall_ms", {})
    for pf_file in sorted(rocprof_dir.glob("*.pftrace")):
        shutil.copy2(pf_file, out_dir / "trace.pftrace")
        break
    trace_gz_mb = write_perfetto_trace(out_dir / "trace.json.gz", pf_events)
    summary.artifact_sizes_mb["trace_json_gz_mb"] = trace_gz_mb
    if not keep_raw:
        shutil.rmtree(rocprof_dir, ignore_errors=True)
    write_summary(out_dir, summary)
    return summary


def _child_main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--device", default="cuda:0")
    parser.add_argument("--model", required=True)
    parser.add_argument("--precision", default="fp32")
    parser.add_argument("--tile", type=int, default=256)
    parser.add_argument("--halo", type=int, default=16)
    parser.add_argument("--wait-tiles", type=int, default=2)
    parser.add_argument("--active-tiles", type=int, default=8)
    parser.add_argument("--image", type=Path, default=None)
    return _execute_rocprof_child(parser.parse_args(argv))


if __name__ == "__main__":
    raise SystemExit(_child_main())
