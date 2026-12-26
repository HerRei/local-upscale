"""Apple Silicon non-root power, residency (IOReport), SMC, and AMC DRAM sidecar."""

from __future__ import annotations

import ctypes
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

SHIMS_DIR = Path(__file__).resolve().parents[1] / "shims"


def compile_c_shim(
    src_name: str,
    cache_dir: Path,
    *,
    shared: bool = False,
    frameworks: tuple[str, ...] = (),
    libs: tuple[str, ...] = (),
) -> Path:
    """Compile a C shim on demand into ``cache_dir/shims`` (never into the repository)."""
    shims_out = cache_dir / "shims"
    shims_out.mkdir(parents=True, exist_ok=True)
    src_path = SHIMS_DIR / src_name
    stem = src_path.stem
    out_path = shims_out / (f"liblsr_{stem}.dylib" if shared else stem)
    if out_path.is_file() and out_path.stat().st_mtime >= src_path.stat().st_mtime:
        return out_path
    clang = shutil.which("clang") or "/usr/bin/clang"
    cmd = [clang, "-O2"]
    if shared:
        cmd.append("-shared")
    cmd.extend([str(src_path), "-o", str(out_path)])
    for fw in frameworks:
        cmd.extend(["-framework", fw])
    for lib in libs:
        cmd.append(f"-l{lib}")
    subprocess.run(cmd, check=True, capture_output=True, text=True)
    return out_path


class IOReportResidencySampler:
    """Zero-compiler libIOReport.dylib state residency sampler (ANE0, GPUPH, PACC, EACC)."""

    def __init__(self) -> None:
        if sys.platform != "darwin":
            raise RuntimeError("IOReport requires macOS")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
        ior = ctypes.CDLL("/usr/lib/libIOReport.dylib")

        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFStringGetCString.argtypes = [
            ctypes.c_void_p,
            ctypes.c_char_p,
            ctypes.c_long,
            ctypes.c_uint32,
        ]
        cf.CFStringGetCString.restype = ctypes.c_bool
        cf.CFDictionaryCreateMutableCopy.argtypes = [
            ctypes.c_void_p,
            ctypes.c_long,
            ctypes.c_void_p,
        ]
        cf.CFDictionaryCreateMutableCopy.restype = ctypes.c_void_p
        cf.CFDictionaryGetValue.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        cf.CFDictionaryGetValue.restype = ctypes.c_void_p
        cf.CFArrayGetCount.argtypes = [ctypes.c_void_p]
        cf.CFArrayGetCount.restype = ctypes.c_long
        cf.CFArrayGetValueAtIndex.argtypes = [ctypes.c_void_p, ctypes.c_long]
        cf.CFArrayGetValueAtIndex.restype = ctypes.c_void_p

        ior.IOReportCopyChannelsInGroup.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_uint64,
            ctypes.c_uint64,
            ctypes.c_uint64,
        ]
        ior.IOReportCopyChannelsInGroup.restype = ctypes.c_void_p
        ior.IOReportMergeChannels.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        ior.IOReportMergeChannels.restype = ctypes.c_int
        ior.IOReportCreateSubscription.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.c_uint64,
            ctypes.c_void_p,
        ]
        ior.IOReportCreateSubscription.restype = ctypes.c_void_p
        ior.IOReportCreateSamples.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
        ior.IOReportCreateSamples.restype = ctypes.c_void_p
        ior.IOReportCreateSamplesDelta.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        ior.IOReportCreateSamplesDelta.restype = ctypes.c_void_p
        ior.IOReportChannelGetChannelName.argtypes = [ctypes.c_void_p]
        ior.IOReportChannelGetChannelName.restype = ctypes.c_void_p
        ior.IOReportChannelGetFormat.argtypes = [ctypes.c_void_p]
        ior.IOReportChannelGetFormat.restype = ctypes.c_int
        ior.IOReportStateGetCount.argtypes = [ctypes.c_void_p]
        ior.IOReportStateGetCount.restype = ctypes.c_int
        ior.IOReportStateGetNameForIndex.argtypes = [ctypes.c_void_p, ctypes.c_int]
        ior.IOReportStateGetNameForIndex.restype = ctypes.c_void_p
        ior.IOReportStateGetResidency.argtypes = [ctypes.c_void_p, ctypes.c_int]
        ior.IOReportStateGetResidency.restype = ctypes.c_int64

        self._cf = cf
        self._ior = ior
        self._utf8 = 0x08000100

        g_soc = ior.IOReportCopyChannelsInGroup(
            self._cfs(b"SoC Stats"), self._cfs(b"Cluster Power States"), 0, 0, 0
        )
        g_gpu = ior.IOReportCopyChannelsInGroup(
            self._cfs(b"GPU Stats"), self._cfs(b"GPU Performance States"), 0, 0, 0
        )
        merged = cf.CFDictionaryCreateMutableCopy(None, 0, g_soc)
        ior.IOReportMergeChannels(merged, g_gpu, None)
        self._subbed = ctypes.c_void_p()
        self._sub = ior.IOReportCreateSubscription(
            None, merged, ctypes.byref(self._subbed), 0, None
        )
        self._s0: Any = None

    def _cfs(self, raw: bytes) -> ctypes.c_void_p:
        return self._cf.CFStringCreateWithCString(None, raw, self._utf8)

    def _py_str(self, ref: ctypes.c_void_p) -> str:
        if not ref:
            return ""
        buf = ctypes.create_string_buffer(256)
        self._cf.CFStringGetCString(ref, buf, 256, self._utf8)
        return buf.value.decode("utf-8", errors="replace")

    def start(self) -> None:
        self._s0 = self._ior.IOReportCreateSamples(self._sub, self._subbed, None)

    def stop(self) -> dict[str, Any]:
        if self._s0 is None:
            return {}
        s1 = self._ior.IOReportCreateSamples(self._sub, self._subbed, None)
        delta = self._ior.IOReportCreateSamplesDelta(self._s0, s1, None)
        arr = self._cf.CFDictionaryGetValue(delta, self._cfs(b"IOReportChannels"))
        count = self._cf.CFArrayGetCount(arr) if arr else 0
        result: dict[str, Any] = {}
        for idx in range(count):
            ch = self._cf.CFArrayGetValueAtIndex(arr, idx)
            if self._ior.IOReportChannelGetFormat(ch) != 2:
                continue
            name = self._py_str(self._ior.IOReportChannelGetChannelName(ch))
            if name not in ("ANE0", "GPUPH", "PACC0", "PACC1", "EACC"):
                continue
            n_states = self._ior.IOReportStateGetCount(ch)
            states: dict[str, int] = {}
            for st_idx in range(n_states):
                st_name = self._py_str(self._ior.IOReportStateGetNameForIndex(ch, st_idx))
                states[st_name] = int(self._ior.IOReportStateGetResidency(ch, st_idx))
            total = sum(states.values()) or 1
            idle_ticks = sum(
                v
                for k, v in states.items()
                if k.upper() in ("OFF", "IDLE", "INACT", "DOWN", "PWROFF")
            )
            result[name] = {
                "active_pct": round(100.0 * (total - idle_ticks) / total, 2),
                "states_24mticks": states,
            }
        return result


class SMCSampler:
    """Whole-Mac AppleSMC PSTR/PHPC sampler with idle-baseline drift guard."""

    def __init__(self, cache_dir: Path, raw_csv: Path) -> None:
        self.bin = compile_c_shim("smc.c", cache_dir, frameworks=("IOKit",))
        self.csv_path = raw_csv
        self._handle: Any = None
        self._proc: subprocess.Popen[str] | None = None

    def start(self, interval_ms: int = 250) -> None:
        self._handle = self.csv_path.open("w", encoding="utf-8")
        self._proc = subprocess.Popen(
            [str(self.bin), "watch", str(interval_ms), "PSTR", "PHPC", "PDTR"],
            stdout=self._handle,
            text=True,
        )

    def stop(self) -> None:
        if self._proc is not None:
            self._proc.terminate()
            self._proc.wait(timeout=5)
            self._proc = None
        if self._handle is not None:
            self._handle.close()
            self._handle = None

    def summarize(
        self, t0: float, t1: float, idle_before: float, idle_after: float
    ) -> dict[str, Any]:
        rows: list[list[float]] = []
        for line in self.csv_path.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                rows.append([float(x) for x in line.split(",")])
            except ValueError:
                pass
        window_rows = [r for r in rows if len(r) >= 2 and t0 <= r[0] <= t1]
        drift_w = abs(idle_after - idle_before)
        if not window_rows or t1 <= t0:
            return {"status": "empty", "idle_drift_w": round(drift_w, 2)}
        mean_w = sum(r[1] for r in window_rows) / len(window_rows)
        idle_mean = 0.5 * (idle_before + idle_after)
        net_w = max(0.0, mean_w - idle_mean)
        dt = t1 - t0
        return {
            "status": "noisy" if drift_w > 2.0 else "clean",
            "idle_before_w": round(idle_before, 2),
            "idle_after_w": round(idle_after, 2),
            "idle_drift_w": round(drift_w, 2),
            "system_mean_w": round(mean_w, 2),
            "net_watts": round(net_w, 2),
            "net_joules": round(net_w * dt, 2),
        }


def measure_smc_idle_watts(cache_dir: Path, duration_s: float = 1.0) -> float:
    """Measure average AppleSMC PSTR watts over ``duration_s``."""
    bin_path = compile_c_shim("smc.c", cache_dir, frameworks=("IOKit",))
    proc = subprocess.Popen(
        [str(bin_path), "watch", "200", "PSTR"],
        stdout=subprocess.PIPE,
        text=True,
    )
    time.sleep(duration_s)
    proc.terminate()
    out, _ = proc.communicate(timeout=5)
    vals: list[float] = []
    for line in out.splitlines():
        parts = line.split(",")
        if len(parts) >= 2:
            try:
                vals.append(float(parts[1]))
            except ValueError:
                pass
    return sum(vals) / len(vals) if vals else 0.0


def sample_amc_and_energy(cache_dir: Path, window_ms: int = 1000) -> dict[str, Any]:
    """Run compiled ioreport_amc shim to sample AMC Stats bytes and GPU Energy."""
    bin_path = compile_c_shim(
        "ioreport_amc.c", cache_dir, frameworks=("CoreFoundation",), libs=("IOReport",)
    )
    amc_out = subprocess.run(
        [str(bin_path), str(window_ms), "AMC Stats"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    energy_out = subprocess.run(
        [str(bin_path), str(window_ms), "Energy Model"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout
    amc: dict[str, int] = {}
    for line in amc_out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 5 and parts[1] == "Perf Counters":
            amc[parts[2]] = int(parts[4])
    energy: dict[str, Any] = {}
    for line in energy_out.splitlines():
        parts = line.split("\t")
        if len(parts) >= 5:
            energy[parts[2]] = {"value": int(parts[4]), "unit": parts[3]}
    return {"amc_bytes": amc, "energy_model": energy}
