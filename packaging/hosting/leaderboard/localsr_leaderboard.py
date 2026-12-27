#!/usr/bin/env python3
"""LocalSR public benchmark leaderboard.

Accepts the anonymised result the app uploads after the user agrees (schema version 3,
Benchmark v4, desktop/src/lib/benchmarkScore.ts `LeaderboardSubmission`), keeps it in its own
SQLite file and publishes it as JSON (the app) and as a plain HTML page (people).

Privacy by construction: nothing but the submission is stored. No IP address, no hash of
one, no cookie, no user or device id and no request log ever reaches disk. The per-client
rate limiter lives in memory only. The board starts empty and only ever shows results that
were submitted: there is no seed, demo or reference data.

Stdlib only. `python localsr_leaderboard.py --help` lists serve and the owner commands.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import io
import ipaddress
import json
import math
import os
import re
import socket
import socketserver
import sqlite3
import statistics
import sys
import threading
import time
from array import array
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

MAX_BODY = 16 * 1024
# The service is part of LocalSR, free software under the GNU AGPL v3 only. Section 13 asks that
# people who use it over the network are offered its source: the page footer and GET /source
# link to it. Set LOCALSR_LEADERBOARD_SOURCE to the tree URL at the deployed commit
# (README.md, Install); without it the link points to the main branch.
SOURCE_DEFAULT = "https://github.com/HerRei/local-upscale/tree/main/packaging/hosting/leaderboard"


def source_url() -> str:
    """Where this service's source is: an https URL from the environment, or the default."""
    url = os.environ.get("LOCALSR_LEADERBOARD_SOURCE", "").strip()
    if re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._~/%-]*", url):
        return url
    return SOURCE_DEFAULT


# Stored runs, hidden ones included, before new runs are refused as "full" (memory stays bounded).
MAX_ROWS = 5000
# How long a statement waits for another connection's lock (the owner CLI) before giving up.
BUSY_TIMEOUT = 2.0
SOCKET_TIMEOUT = 10
# The request line, the headers and the body must all arrive within this many seconds.
REQUEST_DEADLINE = 15.0
# Connections handled at once; past this a connection gets a quick 503 and no thread.
MAX_HANDLERS = 32
PUBLIC_URL = "https://leaderboard.localsr.com/"
OS_NAMES = ("macOS", "Windows", "Linux", "Desktop")
BUCKETS = ("overall", "gpu", "cpu", "npu")
BENCHMARK_VERSION = "localsr-benchmark-v4"
# benchmark_v4_spec.spec_digest(): a build whose frozen constants or workloads differ is not v4.
SPEC_DIGEST = "2b39c967d1904314b1d7cdf8112e58a5d679b47e029e3643df807c2bae4aee13"
# Seconds per input megapixel at the fixed reference score, keyed by benchmark version.
REFERENCES = {
    BENCHMARK_VERSION: {"quick": 0.3591, "best": 7.706, "cleanup": 0.047743},
}
V4_WORKLOAD_IDS = {
    "quick": "bench_v4_pulse_64x8",
    "best": "bench_v4_realplksr_64x28",
    "cleanup": "bench_v4_cleanup",
}
PRESET_WEIGHTS = {"quick": 0.42, "best": 0.43, "cleanup": 0.15}
ALL_PRESETS = ("quick", "best", "cleanup")
PRESET_LABELS = {
    "quick": "Quick",
    "best": "Best",
    "cleanup": "Cleanup",
}
CPU_DEVICES = frozenset({"cpu"})
GPU_DEVICES = frozenset({"mps", "cuda", "rocm", "xpu", "directml", "openvino"})
NPU_DEVICES = frozenset({"coreml", "npu"})
BUCKET_PRESETS = {
    "cpu": ("quick", "best", "cleanup"),
    "gpu": ("quick", "best"),
    "npu": ("quick",),
}
PSNR_FLOORS = {"gpu": 50.0, "npu": 45.0}
# Every accelerator row carries its PSNR against the CPU; a bit-identical output is reported
# as this (real differences on the v4 scenes stay below about 118 dB).
PSNR_IDENTICAL_DB = 200.0
# The engine computes robust CV from timed passes against its frozen 5% steady target.
# Uploads carry rounded percentages and are accepted up to 10% CV.
STEADY_CV_PERCENT = 5.0
MAX_CV_PERCENT = 10.0
# A row may report up to MAX_SECONDS_PER_MP; a CPU that slow on Quick and Best takes about
# 24 000 s under the frozen rules, so a run may take up to a day.
MAX_SECONDS_PER_MP = 10_000
MAX_ELAPSED_SECONDS = 86_400
MAX_SCORE = 100_000_000
THERMAL_STATES = frozenset({"nominal", "fair", "unknown", "not exposed by this backend"})
APP_VERSION = re.compile(r"\d{1,3}\.\d{1,3}\.\d{1,3}(?:-[0-9A-Za-z.]{1,16})?")
BACKEND = re.compile(r"[A-Za-z0-9 ._+-]{1,24}")
ARCH = re.compile(r"[a-z0-9_]{0,12}")
ARCH_PROFILE_ID = re.compile(r"[a-z0-9_]{1,48}")
ARCH_PRECISION = re.compile(r"[a-z0-9_]{1,12}")
ARCH_UNITS = frozenset({"out_mp", "run", "tile1024", "frame"})
URLISH = re.compile(
    r"https?:|://|(?<![^\s@])[^\s@]+@[^\s@]+\.[A-Za-z]{2,}|[A-Za-z]:\\|^/", re.IGNORECASE
)
# A bare domain: dot-separated labels ending in a letters-only, TLD-like label ("www.example.com",
# "evil.io", including FQDN trailing dots). "2.80GHz" and "ATI-4.8.101" do not match: their last
# label is not letters only.
DOMAINISH = re.compile(
    r"(?<![\w.-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,24}\.*(?![\w.-])", re.IGNORECASE
)
IPV4ISH = re.compile(r"(?<![\d.])\d{1,3}(?:\.\d{1,3}){3}\.*(?![\d.])")

SCHEMA = """
CREATE TABLE IF NOT EXISTS submissions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_hour INTEGER NOT NULL,
    hidden INTEGER NOT NULL DEFAULT 0,
    fingerprint TEXT NOT NULL,
    group_key TEXT NOT NULL,
    os TEXT NOT NULL,
    suite_tier TEXT NOT NULL,
    app_version TEXT NOT NULL,
    overall INTEGER NOT NULL,
    cpu_score INTEGER, gpu_score INTEGER, npu_score INTEGER,
    label TEXT NOT NULL,
    payload TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS submissions_group ON submissions(group_key);
CREATE INDEX IF NOT EXISTS submissions_fp ON submissions(fingerprint, created_hour);
CREATE INDEX IF NOT EXISTS submissions_hour ON submissions(created_hour);
-- Accepted runs per clock hour, for the hourly cap; a delete does not give a slot back.
CREATE TABLE IF NOT EXISTS hourly(hour INTEGER PRIMARY KEY, accepted INTEGER NOT NULL);
"""


class Invalid(ValueError):
    pass


class Scrub(RuntimeError):
    """A delete removed the rows but could not yet clear every copy from the files."""


# ---------------------------------------------------------------- validation


def _unique_keys(pairs) -> dict:
    """json object_pairs_hook: a key given twice is refused instead of the last one winning."""
    out = {}
    for key, value in pairs:
        if key in out:
            raise Invalid(f"duplicate field {key!r}")
        out[key] = value
    return out


def _obj(value, keys: dict, where: str) -> dict:
    """An object with exactly these keys (value = required). Unknown keys are rejected."""
    if not isinstance(value, dict):
        raise Invalid(f"{where} must be an object")
    extra = set(value) - set(keys)
    if extra:
        raise Invalid(f"{where}: unknown field {sorted(extra)[0]!r}")
    missing = set(keys) - set(value)
    if missing:
        raise Invalid(f"{where}: missing field {sorted(missing)[0]!r}")
    return value


def _num(value, where: str, lo: float, hi: float, integer=False, nullable=False):
    if value is None and nullable:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise Invalid(f"{where} must be a number")
    if isinstance(value, float) and not math.isfinite(value):
        raise Invalid(f"{where} must be finite")
    if integer and (isinstance(value, float) and value != int(value)):
        raise Invalid(f"{where} must be a whole number")
    if not lo <= value <= hi:
        raise Invalid(f"{where} out of range")
    return int(value) if integer else (float(value) + 0.0)


def _bool(value, where: str) -> bool:
    if not isinstance(value, bool):
        raise Invalid(f"{where} must be true or false")
    return value


def _text(value, where: str, maxlen: int, pattern=None, allow_empty=False) -> str:
    if not isinstance(value, str):
        raise Invalid(f"{where} must be a string")
    if (not value and not allow_empty) or len(value) > maxlen:
        raise Invalid(f"{where} has a bad length")
    if not value.isprintable() or value != value.strip() or "  " in value:
        raise Invalid(f"{where} has unprintable or untidy characters")
    if pattern is not None and not pattern.fullmatch(value):
        raise Invalid(f"{where} has a bad format")
    if any(c in value for c in '<>"\\') or URLISH.search(value) or _addressish(value):
        # Hardware names and labels never contain these; a URL, e-mail, path or address
        # would be a leak, and a domain on the public page would be an advert.
        raise Invalid(f"{where} does not look like a hardware name")
    return value


def _addressish(value: str) -> bool:
    if DOMAINISH.search(value) or IPV4ISH.search(value):
        return True
    for token in re.split(r"[\s()\[\],;/=]+", value):
        candidate = token.strip(".")
        if candidate.count(":") >= 2:
            try:
                ipaddress.ip_address(candidate)
                return True
            except ValueError:
                pass
    return False


def bucket_of(device_type: str) -> str:
    if not isinstance(device_type, str):
        raise Invalid("device_type must be a string")
    if device_type in CPU_DEVICES:
        return "cpu"
    if device_type in GPU_DEVICES:
        return "gpu"
    if device_type in NPU_DEVICES:
        return "npu"
    raise Invalid(f"unknown device_type {device_type!r}")


def _js_round(value: float) -> int:
    """Match JavaScript Math.round() for positive values (half away from zero)."""
    return math.floor(value + 0.5)


def part_score(preset: str, seconds: float, version: str = BENCHMARK_VERSION) -> int:
    return max(1, _js_round(1000 * REFERENCES[version][preset] / seconds))


def weighted_geomean(pairs) -> int | None:
    pairs = [(s, w) for s, w in pairs if s > 0 and w > 0]
    if not pairs:
        return None
    total = sum(w for _, w in pairs)
    return _js_round(math.exp(sum((w / total) * math.log(s) for s, w in pairs)))


def overall_score(workloads: list[dict]) -> int | None:
    best: dict[str, int] = {}
    for w in workloads:
        best[w["preset"]] = max(best.get(w["preset"], 0), w["score"])
    if set(best) != set(ALL_PRESETS):
        return None
    return weighted_geomean([(best[p], PRESET_WEIGHTS[p]) for p in ALL_PRESETS])


def bucket_score(workloads: list[dict], bucket: str) -> int | None:
    required = BUCKET_PRESETS[bucket]
    by_device: dict[tuple[str, int], dict[str, int]] = {}
    for w in workloads:
        if bucket_of(w["device_type"]) != bucket:
            continue
        by_device.setdefault((w["device_type"], w["device_slot"]), {})[w["preset"]] = w["score"]
    complete = [
        weighted_geomean([(parts[p], PRESET_WEIGHTS[p]) for p in required])
        for parts in by_device.values()
        if all(p in parts for p in required)
    ]
    return max(complete) if complete else None


def validate(data) -> dict:
    """Return the submission as a canonical dict, or raise Invalid."""
    if not isinstance(data, dict):
        raise Invalid("submission must be an object")
    schema = data.get("schema_version")
    if type(schema) is not int or schema != 3:
        raise Invalid("schema_version must be 3")
    top = _obj(
        data,
        dict.fromkeys(
            "schema_version benchmark_version spec_digest app_version suite_tier "
            "hardware_combo hardware scores workloads integrity sweep_revision arch_speeds".split()
        ),
        "submission",
    )
    out: dict = {"schema_version": 3}
    bench_ver = top["benchmark_version"]
    if not isinstance(bench_ver, str) or bench_ver != BENCHMARK_VERSION:
        raise Invalid("unsupported benchmark_version")
    out["benchmark_version"] = bench_ver
    if not isinstance(top["spec_digest"], str) or top["spec_digest"] != SPEC_DIGEST:
        raise Invalid("spec_digest does not match localsr-benchmark-v4")
    out["spec_digest"] = SPEC_DIGEST
    out["app_version"] = _text(top["app_version"], "app_version", 24, APP_VERSION)
    tier = top["suite_tier"]
    if not isinstance(tier, str) or tier != "standard":
        raise Invalid("suite_tier must be standard")
    out["suite_tier"] = tier
    out["hardware_combo"] = _text(top["hardware_combo"], "hardware_combo", 180)

    hw = _obj(
        top["hardware"],
        dict.fromkeys("cpu gpu npu ram_gb unified_memory os arch".split()),
        "hardware",
    )
    cpu = _obj(
        hw["cpu"], dict.fromkeys("name physical_cores logical_cores avx2".split()), "hardware.cpu"
    )
    physical = _num(cpu["physical_cores"], "cpu.physical_cores", 0, 1024, integer=True)
    logical = _num(cpu["logical_cores"], "cpu.logical_cores", 0, 2048, integer=True)
    if logical < physical:
        raise Invalid("cpu.logical_cores below physical_cores")
    ocpu = {
        "name": _text(cpu["name"], "cpu.name", 80),
        "physical_cores": physical,
        "logical_cores": logical,
        "avx2": _bool(cpu["avx2"], "cpu.avx2"),
    }
    ogpu = None
    if hw["gpu"] is not None:
        gpu = _obj(
            hw["gpu"], dict.fromkeys("name backend vram_gb unified_memory".split()), "hardware.gpu"
        )
        ogpu = {
            "name": _text(gpu["name"], "gpu.name", 80),
            "backend": _text(gpu["backend"], "gpu.backend", 24, BACKEND),
            "vram_gb": _num(gpu["vram_gb"], "gpu.vram_gb", 1, 4096, integer=True, nullable=True),
            "unified_memory": _bool(gpu["unified_memory"], "gpu.unified_memory"),
        }
    onpu = None
    if hw["npu"] is not None:
        npu = _obj(hw["npu"], dict.fromkeys("name backend".split()), "hardware.npu")
        onpu = {
            "name": _text(npu["name"], "npu.name", 80),
            "backend": _text(npu["backend"], "npu.backend", 24, BACKEND),
        }
    if not isinstance(hw["os"], str) or hw["os"] not in OS_NAMES:
        raise Invalid("hardware.os is not a known label")
    out["hardware"] = {
        "cpu": ocpu,
        "gpu": ogpu,
        "npu": onpu,
        "ram_gb": _num(hw["ram_gb"], "ram_gb", 0, 4096, integer=True),
        "unified_memory": _bool(hw["unified_memory"], "unified_memory"),
        "os": hw["os"],
        "arch": _text(hw["arch"], "arch", 12, ARCH, allow_empty=True),
    }
    if ocpu["name"] not in out["hardware_combo"]:
        raise Invalid("hardware_combo does not match the hardware")

    wl = top["workloads"]
    if not isinstance(wl, list) or not 1 <= len(wl) <= 32:
        raise Invalid("workloads must hold 1 to 32 entries")
    workloads = []
    seen_workloads: set[tuple[str, str, int]] = set()
    has_gpu_row = False
    has_npu_row = False
    for i, item in enumerate(wl):
        w = _obj(
            item,
            dict.fromkeys(
                "preset model_id device_type device_slot score seconds_per_input_mp psnr_db cv_percent".split()
            ),
            f"workloads[{i}]",
        )
        preset = w["preset"]
        if not isinstance(preset, str) or preset not in V4_WORKLOAD_IDS:
            raise Invalid(f"workloads[{i}].preset is unknown")
        model_id = w["model_id"]
        if not isinstance(model_id, str) or model_id != V4_WORKLOAD_IDS[preset]:
            raise Invalid(f"workloads[{i}].model_id does not match {preset}")
        device = w["device_type"]
        bucket = bucket_of(device)
        if preset not in BUCKET_PRESETS[bucket]:
            raise Invalid(f"workloads[{i}]: {preset} is not allowed on {bucket}")
        slot = _num(w["device_slot"], f"workloads[{i}].device_slot", 0, 15, integer=True)
        if bucket == "cpu" and slot != 0:
            raise Invalid(f"workloads[{i}]: the CPU is device_slot 0")
        key = (preset, device, slot)
        if key in seen_workloads:
            raise Invalid(f"workloads[{i}] duplicates an earlier workload entry")
        seen_workloads.add(key)
        if bucket == "gpu":
            has_gpu_row = True
        elif bucket == "npu":
            has_npu_row = True
        seconds = _num(
            w["seconds_per_input_mp"],
            f"workloads[{i}].seconds_per_input_mp",
            1e-4,
            MAX_SECONDS_PER_MP,
        )
        score = _num(w["score"], f"workloads[{i}].score", 1, MAX_SCORE, integer=True)
        # Stored and ranked: the server's own score from the reported seconds. The slack only
        # absorbs rounding differences between the app and here.
        recomputed = part_score(preset, seconds, out["benchmark_version"])
        if abs(score - recomputed) > 1:
            raise Invalid(f"workloads[{i}].score does not match seconds_per_input_mp")
        if bucket == "cpu":
            if w["psnr_db"] is not None:
                raise Invalid(f"workloads[{i}].psnr_db must be null for cpu")
            psnr = None
        else:
            psnr = _num(
                w["psnr_db"], f"workloads[{i}].psnr_db", PSNR_FLOORS[bucket], PSNR_IDENTICAL_DB
            )
        cv = _num(w["cv_percent"], f"workloads[{i}].cv_percent", 0, MAX_CV_PERCENT)
        workloads.append(
            {
                "preset": preset,
                "model_id": model_id,
                "device_type": device,
                "device_slot": slot,
                "score": recomputed,
                "seconds_per_input_mp": seconds,
                "psnr_db": psnr,
                "cv_percent": cv,
            }
        )
    if has_gpu_row and ogpu is None:
        raise Invalid("gpu workload without hardware.gpu")
    if has_npu_row and onpu is None:
        raise Invalid("npu workload without hardware.npu")
    # What a real client always sends: the CPU runs Quick and Best first, as every
    # accelerator row's reference; Metal and Core ML exist only on macOS, and Core ML rows
    # come from the Apple Neural Engine.
    cpu_parts = {w["preset"] for w in workloads if w["device_type"] == "cpu"}
    if not {"quick", "best"} <= cpu_parts:
        raise Invalid("workloads must include the CPU's quick and best rows")
    device_types = {w["device_type"] for w in workloads}
    if device_types & {"mps", "coreml"} and out["hardware"]["os"] != "macOS":
        raise Invalid("Metal and Core ML workloads come only from macOS")
    if "coreml" in device_types and (onpu is None or onpu["backend"] != "Core ML"):
        raise Invalid("coreml workloads need the Apple Neural Engine as hardware.npu")
    out["workloads"] = workloads

    sc = _obj(top["scores"], dict.fromkeys("overall cpu gpu npu".split()), "scores")
    scores = {"overall": _num(sc["overall"], "scores.overall", 1, MAX_SCORE, integer=True)}
    for name in ("cpu", "gpu", "npu"):
        scores[name] = _num(sc[name], f"scores.{name}", 1, MAX_SCORE, integer=True, nullable=True)
    expected_overall = overall_score(workloads)
    if expected_overall is None:
        raise Invalid("workloads must include quick, best, and cleanup")
    if abs(scores["overall"] - expected_overall) > 1:
        raise Invalid("scores.overall does not match the workloads")
    recomputed_scores: dict[str, int | None] = {"overall": expected_overall}
    for name in ("cpu", "gpu", "npu"):
        expect = bucket_score(workloads, name)
        if expect is None:
            if scores[name] is not None:
                raise Invalid(f"scores.{name} without a complete {name} device")
        elif scores[name] is None or abs(scores[name] - expect) > 1:
            raise Invalid(f"scores.{name} does not match the workloads")
        recomputed_scores[name] = expect
    out["scores"] = recomputed_scores

    ig = _obj(
        top["integrity"],
        dict.fromkeys(
            "stable max_cv_percent min_psnr_db thermal_state elapsed_seconds workload_check".split()
        ),
        "integrity",
    )
    stable_flag = _bool(ig["stable"], "integrity.stable")
    max_cv = _num(ig["max_cv_percent"], "integrity.max_cv_percent", 0, MAX_CV_PERCENT)
    if (stable_flag and max_cv > STEADY_CV_PERCENT) or (
        not stable_flag and max_cv < STEADY_CV_PERCENT
    ):
        raise Invalid("integrity.stable does not match max_cv_percent")
    expected_max_cv = max(w["cv_percent"] for w in workloads)
    if abs(max_cv - expected_max_cv) > 0.01 + 1e-9:
        raise Invalid("integrity.max_cv_percent does not match workloads")
    non_cpu_psnrs = [
        w["psnr_db"]
        for w in workloads
        if bucket_of(w["device_type"]) != "cpu" and w["psnr_db"] is not None
    ]
    if not non_cpu_psnrs:
        if ig["min_psnr_db"] is not None:
            raise Invalid("integrity.min_psnr_db must be null when no non-cpu psnr is present")
        min_psnr = None
    else:
        min_psnr = _num(ig["min_psnr_db"], "integrity.min_psnr_db", 0, PSNR_IDENTICAL_DB)
        if abs(min_psnr - min(non_cpu_psnrs)) > 0.01 + 1e-9:
            raise Invalid("integrity.min_psnr_db does not match workloads")
    thermal = ig["thermal_state"]
    if not isinstance(thermal, str) or thermal not in THERMAL_STATES:
        raise Invalid("integrity.thermal_state is not accepted")
    workload_check = ig["workload_check"]
    if not isinstance(workload_check, str) or workload_check != "ok":
        raise Invalid("integrity.workload_check must be ok")
    out["integrity"] = {
        "stable": stable_flag,
        "max_cv_percent": max_cv,
        "min_psnr_db": min_psnr,
        "thermal_state": thermal,
        "elapsed_seconds": _num(
            ig["elapsed_seconds"], "integrity.elapsed_seconds", 10, MAX_ELAPSED_SECONDS
        ),
        "workload_check": workload_check,
    }

    sweep_revision = _num(top["sweep_revision"], "sweep_revision", 0, 999, integer=True)
    rows = top["arch_speeds"]
    if not isinstance(rows, list) or len(rows) > 64:
        raise Invalid("arch_speeds must hold at most 64 entries")
    if rows and sweep_revision < 1:
        raise Invalid("sweep_revision must be at least 1 when arch_speeds is non-empty")
    out["sweep_revision"] = sweep_revision
    arch_speeds = []
    seen_arch: set[tuple[str, str, str, str]] = set()
    for i, item in enumerate(rows):
        where = f"arch_speeds[{i}]"
        row = _obj(
            item,
            dict.fromkeys("profile_id device_type precision unit seconds cv_percent".split()),
            where,
        )
        profile_id = _text(row["profile_id"], f"{where}.profile_id", 48, ARCH_PROFILE_ID)
        device = row["device_type"]
        bucket_of(device)
        precision = _text(row["precision"], f"{where}.precision", 12, ARCH_PRECISION)
        unit = row["unit"]
        if not isinstance(unit, str) or unit not in ARCH_UNITS:
            raise Invalid(f"{where}.unit is unknown")
        key = (profile_id, device, precision, unit)
        if key in seen_arch:
            raise Invalid(f"{where} duplicates an earlier arch_speeds entry")
        seen_arch.add(key)
        arch_speeds.append(
            {
                "profile_id": profile_id,
                "device_type": device,
                "precision": precision,
                "unit": unit,
                "seconds": _num(row["seconds"], f"{where}.seconds", 1e-6, 7200),
                "cv_percent": _num(row["cv_percent"], f"{where}.cv_percent", 0, 100),
            }
        )
    out["arch_speeds"] = arch_speeds
    return out


# ------------------------------------------------------------------ storage


def _chip(name: str | None) -> str:
    s = (name or "").lower()
    s = re.sub(r"\(\d+c\)", "", s)
    whole = re.sub(r"[^a-z0-9]+", " ", s).strip()
    s = re.sub(r"\b(nvidia geforce|amd radeon|gpu|graphics)\b", "", s)
    # A name made only of those words ("AMD Radeon Graphics", a Ryzen's integrated GPU) keeps them,
    # so it does not group with the same machine without a GPU.
    return re.sub(r"[^a-z0-9]+", " ", s).strip() or whole


# The app's engine cleans the brand the same way (localsr/core/hardware.py, clean_cpu_name;
# cases in desktop/src/lib/cpu-names.fixture.json). Change both together.
_CPU_NAME_NOISE = (
    re.compile(r"\((?:R|TM|C)\)|[®™©]", re.IGNORECASE),  # trademark marks
    re.compile(r"@\s*[\d.]+\s*[GM]Hz.*$", re.IGNORECASE),  # nominal clock
    re.compile(r"\b\d+-Core Processor\b", re.IGNORECASE),  # AMD's core count
    re.compile(r"\s(?:with|w/)\s+Radeon\b.*$", re.IGNORECASE),  # AMD's integrated GPU
    re.compile(r"\b(?:CPU|Processor)\b", re.IGNORECASE),
    re.compile(r'[<>"\\]'),
)
CPU_NAME_MAX = 80


def clean_cpu_name(raw: str) -> str:
    """A processor brand string as people know it ("Intel(R) Core(TM) i7-8700K CPU @ 3.70GHz"
    becomes "Intel Core i7-8700K"). Empty when nothing but noise is left."""
    name = raw
    for pattern in _CPU_NAME_NOISE:
        name = pattern.sub(" ", name)
    out = ""
    for word in name.split():
        longer = f"{out} {word}" if out else word
        if len(longer) > CPU_NAME_MAX:
            break
        out = longer
    return out.strip(" -")


def group_key(sub: dict) -> str:
    hw = sub["hardware"]
    gpu = hw["gpu"] or {}
    cpu = hw["cpu"]["name"]
    vram = str(gpu.get("vram_gb") or 0) if hw["gpu"] and not gpu.get("unified_memory") else ""
    return "|".join(
        [
            # One processor under its registry string and its clean name is one group.
            _chip(clean_cpu_name(cpu) or cpu),
            _chip(gpu.get("name")),
            vram,
            (gpu.get("backend") or "").strip().lower(),
            _chip((hw["npu"] or {}).get("name")),
            str(hw["ram_gb"]),
            "u" if hw["unified_memory"] else "d",
            hw["os"].lower(),
            sub["suite_tier"],
            sub["benchmark_version"],
        ]
    )


def fingerprint(sub: dict) -> str:
    blob = json.dumps(sub, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(blob).hexdigest()


def combo_of(hw: dict) -> str:
    """The one-line hardware label, built here from the structured fields."""
    cpu = hw["cpu"]
    parts = [cpu["name"]]
    gpu = hw["gpu"]
    if gpu:
        vram = f" ({gpu['vram_gb']} GB)" if gpu["vram_gb"] and not gpu["unified_memory"] else ""
        parts.append(f"{gpu['name']}{vram}")
    if hw["npu"]:
        parts.append(hw["npu"]["name"])
    if hw["ram_gb"]:
        parts.append(f"{hw['ram_gb']} GB {'Unified' if hw['unified_memory'] else 'RAM'}")
    parts.append(hw["os"])
    return " · ".join(parts)


class Store:
    """One SQLite connection shared by the handler threads; every use of it holds `lock`."""

    def __init__(self, path: Path | str):
        self.path = str(path)
        self.db = sqlite3.connect(
            self.path, check_same_thread=False, isolation_level=None, timeout=BUSY_TIMEOUT
        )
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute(
            "PRAGMA secure_delete=ON"
        )  # a deleted run is overwritten, not just unlinked
        self.db.executescript(SCHEMA)
        self._recompute_group_keys()
        self.lock = threading.Lock()

    def _recompute_group_keys(self) -> None:
        rows = self.db.execute("SELECT id,group_key,payload FROM submissions").fetchall()
        updates = []
        for row_id, stored_key, raw_payload in rows:
            try:
                expected = group_key(json.loads(raw_payload))
            except (ValueError, KeyError, TypeError):
                continue
            if stored_key != expected:
                updates.append((expected, row_id))
        if not updates:
            return
        self.db.execute("BEGIN IMMEDIATE")
        try:
            self.db.executemany("UPDATE submissions SET group_key=? WHERE id=?", updates)
            self.db.execute("COMMIT")
        except BaseException:
            if self.db.in_transaction:
                self.db.execute("ROLLBACK")
            raise

    def add(
        self,
        sub: dict,
        now: float,
        cap: int | None = None,
        read_only=None,
        max_rows: int | None = None,
        dup_window=7 * 86400,
    ) -> str:
        """Store a validated submission: "added", "duplicate", "busy" (the hourly cap), "full"
        (`max_rows` stored, hidden ones included) or "read_only" (the `read_only` callable said
        so, asked again right before the insert).

        The duplicate check, the cap and the insert happen in one transaction under the lock."""
        fp = fingerprint(sub)
        hour = int(now // 3600 * 3600)
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                since = int(now - dup_window) // 3600 * 3600
                status = self._add(sub, fp, hour, cap, since, read_only, max_rows)
                self.db.execute("COMMIT" if status == "added" else "ROLLBACK")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            return status

    def _add(self, sub, fp, hour, cap, since, read_only, max_rows) -> str:
        if self.db.execute(
            "SELECT 1 FROM submissions WHERE fingerprint=? AND created_hour>=? LIMIT 1", (fp, since)
        ).fetchone():
            return "duplicate"
        row = self.db.execute("SELECT accepted FROM hourly WHERE hour=?", (hour,)).fetchone()
        if cap is not None and row and row[0] >= cap:
            return "busy"
        if max_rows is not None:
            if self.db.execute("SELECT COUNT(*) FROM submissions").fetchone()[0] >= max_rows:
                return "full"
        if read_only is not None and read_only():
            return "read_only"
        sc = sub["scores"]
        self.db.execute(
            "INSERT INTO submissions(created_hour,fingerprint,group_key,os,suite_tier,app_version,"
            "overall,cpu_score,gpu_score,npu_score,label,payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                hour,
                fp,
                group_key(sub),
                sub["hardware"]["os"],
                sub["suite_tier"],
                sub["app_version"],
                sc["overall"],
                sc["cpu"],
                sc["gpu"],
                sc["npu"],
                combo_of(sub["hardware"]),
                json.dumps(sub, sort_keys=True, separators=(",", ":")),
            ),
        )
        self.db.execute(
            "INSERT INTO hourly(hour,accepted) VALUES(?,1) "
            "ON CONFLICT(hour) DO UPDATE SET accepted=accepted+1",
            (hour,),
        )
        self.db.execute("DELETE FROM hourly WHERE hour<?", (hour - 86400,))
        return "added"

    def groups(self) -> list[dict]:
        """Visible runs merged per hardware combination, medians per bucket."""
        for attempt in range(2):
            with self.lock:
                rows = self.db.execute(
                    "SELECT id,group_key,overall,cpu_score,gpu_score,npu_score,app_version,label "
                    "FROM submissions WHERE hidden=0 ORDER BY id"
                ).fetchall()
            by: dict[str, list] = {}
            for r in rows:
                by.setdefault(r[1], []).append(r)
            # The run closest to the median stands for the group's workload times. The hardware
            # shown is the most common original label, ties to the earliest, so one spelling
            # variant cannot rename a group.
            reps, labels = {}, {}
            for key, runs in by.items():
                median_overall = statistics.median(r[2] for r in runs)
                reps[key] = min(runs, key=lambda r, m=median_overall: (abs(r[2] - m), -r[0]))[0]
                count, first = {}, {}
                for r in runs:
                    count[r[7]] = count.get(r[7], 0) + 1
                    first.setdefault(r[7], r[0])
                labels[key] = first[max(count, key=lambda label: (count[label], -first[label]))]
            needed = sorted(set(reps.values()) | set(labels.values()))
            payloads = self._payloads(needed)
            # A concurrent CLI delete can remove a chosen id between the scan and _payloads().
            # Retry once to pick up the post-delete rows; if still racing, skip deleted groups.
            if len(payloads) < len(needed) and attempt == 0:
                continue
            out = []
            for key, runs in by.items():
                full = payloads.get(reps[key])
                label_payload = payloads.get(labels[key])
                if full is None or label_payload is None:
                    continue

                def med(i, runs=runs):
                    vals = [r[i] for r in runs if r[i] is not None]
                    return round(statistics.median(vals)) if vals else None

                overalls = [r[2] for r in runs]
                # Only what the page and the JSON show; the rest of the payload stays on disk.
                sub = {
                    "hardware": label_payload["hardware"],
                    "workloads": full["workloads"],
                    "suite_tier": full["suite_tier"],
                    "benchmark_version": full.get("benchmark_version", BENCHMARK_VERSION),
                }
                out.append(
                    {
                        "id": "comm-" + hashlib.sha1(key.encode()).hexdigest()[:12],
                        "sub": sub,
                        "app_version": runs[-1][6],
                        "runs": len(runs),
                        "overall": med(2),
                        "cpu": med(3),
                        "gpu": med(4),
                        "npu": med(5),
                        "min": min(overalls),
                        "max": max(overalls),
                    }
                )
            return out
        return []

    def data_version(self) -> int:
        """Changes whenever another connection (the owner CLI) commits to the database."""
        with self.lock:
            return self.db.execute("PRAGMA data_version").fetchone()[0]

    def _payloads(self, ids: list[int]) -> dict[int, dict]:
        out = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            with self.lock:
                rows = self.db.execute(
                    f"SELECT id,payload FROM submissions WHERE id IN ({','.join('?' * len(chunk))})",
                    chunk,
                ).fetchall()
            out.update((r[0], json.loads(r[1])) for r in rows)
        return out

    # ---- owner commands
    def find(self, match: str, oldest: bool = False):
        like = f"%{match}%"
        with self.lock:
            return self.db.execute(
                # The label the board shows (built from the structured fields), not the
                # client's own hardware_combo, which only has to contain the CPU name.
                "SELECT id,created_hour,hidden,overall,os,app_version,label FROM submissions "
                "WHERE label LIKE ? "
                f"ORDER BY id {'ASC' if oldest else 'DESC'} LIMIT 200",
                (like,),
            ).fetchall()

    def set_hidden(self, ids, hidden: int) -> int:
        with self.lock:
            return sum(
                self.db.execute("UPDATE submissions SET hidden=? WHERE id=?", (hidden, i)).rowcount
                for i in ids
            )

    def delete(self, ids) -> int:
        """Delete runs for good: the rows, then every copy SQLite keeps (WAL frames, free pages).

        Raises Scrub if a reader blocked the final checkpoint; the rows are gone by then, and
        running delete again finishes the job."""
        with self.lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                n = sum(
                    self.db.execute("DELETE FROM submissions WHERE id=?", (i,)).rowcount
                    for i in ids
                )
                self.db.execute("COMMIT")
            except BaseException:
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise
            self._checkpoint()
            self.db.execute("VACUUM")  # rewrite the file: no free page or slack keeps a byte
            self._checkpoint()
        return n

    def _checkpoint(self) -> None:
        """Copy the WAL into the main file and truncate it to zero bytes."""
        busy = self.db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]
        if busy:
            raise Scrub("another connection kept the write-ahead log open")


def rank_groups(groups: list[dict], bucket: str, os_name: str | None = None) -> list[dict]:
    """Groups with a score in the bucket, best first; ties share the next rank and sort by label."""
    scored = [
        dict(g)  # a copy: the groups are shared by concurrent requests
        for g in groups
        if g[bucket] is not None
        and (os_name in (None, "all") or g["sub"]["hardware"]["os"] == os_name)
    ]
    scored.sort(key=lambda g: (-g[bucket], combo_of(g["sub"]["hardware"]).lower(), g["id"]))
    prev, rank = None, 0
    for i, g in enumerate(scored, 1):
        if g[bucket] != prev:
            rank, prev = i, g[bucket]
        g["rank"] = rank
    return scored


def time_summary(sub: dict, bucket: str) -> list[dict]:
    """Best seconds per input MP per preset, within the bucket's devices."""
    best: dict[str, dict] = {}
    for w in sub["workloads"]:
        if bucket != "overall" and bucket_of(w["device_type"]) != bucket:
            continue
        cur = best.get(w["preset"])
        if cur is None or w["seconds_per_input_mp"] < cur["seconds_per_input_mp"]:
            best[w["preset"]] = w
    order = list(PRESET_LABELS)
    return [best[p] for p in order if p in best]


# --------------------------------------------------------------- JSON payload


def entry_json(g: dict) -> dict:
    sub, hw = g["sub"], g["sub"]["hardware"]
    return {
        "id": g["id"],
        "hardware_combo": combo_of(hw),
        "suite_tier": sub["suite_tier"],
        "benchmark_version": sub.get("benchmark_version", BENCHMARK_VERSION),
        "hardware": {
            "cpu": {"name": hw["cpu"]["name"]},
            "gpu": hw["gpu"]
            and {k: hw["gpu"][k] for k in ("name", "backend", "vram_gb", "unified_memory")},
            "npu": hw["npu"] and {"name": hw["npu"]["name"]},
            "ram_gb": hw["ram_gb"],
            "unified_memory": hw["unified_memory"],
            "os": hw["os"],
        },
        "scores": {"overall": g["overall"], "cpu": g["cpu"], "gpu": g["gpu"], "npu": g["npu"]},
        "runs": g["runs"],
        "min_overall": g["min"],
        "max_overall": g["max"],
        "app_version": g["app_version"],
    }


def _board_sort_key(g: dict):
    return (
        g["sub"].get("benchmark_version", BENCHMARK_VERSION),
        -g["overall"],
        combo_of(g["sub"]["hardware"]).lower(),
        g["id"],
    )


def _synthetic_group(sub: dict, group_id: str) -> dict:
    sc = sub["scores"]
    return {
        "id": group_id,
        "sub": {
            "hardware": sub["hardware"],
            "workloads": sub["workloads"],
            "suite_tier": sub["suite_tier"],
            "benchmark_version": sub.get("benchmark_version", BENCHMARK_VERSION),
        },
        "app_version": sub["app_version"],
        "runs": 1,
        "overall": sc["overall"],
        "cpu": sc["cpu"],
        "gpu": sc["gpu"],
        "npu": sc["npu"],
        "min": sc["overall"],
        "max": sc["overall"],
    }


def _splice_entry_parts(
    entries_view: memoryview, offsets: array, idx: int, extra_blob: bytes
) -> tuple:
    n = len(offsets)
    if n == 0:
        return (b"[", extra_blob, b"]")
    if idx <= 0:
        return (b"[", extra_blob, b",", entries_view[1:])
    if idx >= n:
        return (entries_view[:-1], b",", extra_blob, b"]")
    pos = offsets[idx]
    return (entries_view[:pos], extra_blob, b",", entries_view[pos:])


def board_payload(groups: list[dict], now: float) -> dict:
    """Return all groups so the app can filter and rank the complete board."""
    ranked = sorted(groups, key=_board_sort_key)
    return {
        "message": ""
        if groups
        else "No results yet. Run the benchmark in LocalSR and share yours.",
        "entries": [entry_json(g) for g in ranked],
        "total_entries": len(groups),
        "total_runs": sum(g["runs"] for g in groups),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now // 60 * 60)),
        "leaderboard_url": PUBLIC_URL,
    }


def placement(groups: list[dict], group_id: str, fallback: dict | None = None) -> dict:
    candidate = next((g for g in groups if g["id"] == group_id), None)
    synthetic = False
    if candidate is None:
        if fallback is None:
            return {"rank": None, "percentile": None, "total_entries": 0}
        candidate = fallback
        synthetic = True
    version = candidate["sub"].get("benchmark_version", BENCHMARK_VERSION)
    score = candidate["overall"]
    total = 1 if (synthetic and score is not None) else 0
    better = 0
    for g in groups:
        if (
            g["sub"].get("benchmark_version", BENCHMARK_VERSION) == version
            and g["overall"] is not None
        ):
            total += 1
            if score is not None and g["overall"] > score:
                better += 1
    rank = better + 1 if score is not None else None
    pct = None
    if rank is not None and total > 1:
        pct = max(1, min(99, round((total - rank) / (total - 1) * 100)))
    return {"rank": rank, "percentile": pct, "total_entries": total}


# ------------------------------------------------------------------ HTML page

CSS = """
:root{color-scheme:light dark;--bg:#fff;--fg:#1a1a1a;--mut:#5c5c5c;--line:#d8d8d8;--row:#f6f6f6}
@media(prefers-color-scheme:dark){:root{--bg:#161616;--fg:#e8e8e8;--mut:#a0a0a0;--line:#383838;--row:#1f1f1f}}
body{margin:0 auto;padding:1.5rem 1rem 4rem;max-width:68rem;background:var(--bg);color:var(--fg);
font:16px/1.5 system-ui,sans-serif}
h1{font-size:1.6rem;margin:0 0 .25rem}h2{font-size:1.2rem;margin:2rem 0 .5rem}
p,li{max-width:46rem}.mut{color:var(--mut)}
nav a{margin-right:.9rem}a{color:inherit}
table{border-collapse:collapse;width:100%;font-size:.92rem}
th,td{text-align:left;padding:.35rem .5rem;border-bottom:1px solid var(--line);vertical-align:top}
tbody tr:nth-child(even){background:var(--row)}
.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.wrap{overflow-x:auto}
"""


def _e(value) -> str:
    return html.escape(str(value), quote=True)


def _clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[: n - 1].rstrip() + "…"


def render_page(
    groups: list[dict], os_name: str = "all", top: int = 25, now: float | None = None
) -> str:
    now = time.time() if now is None else now
    total_runs = sum(g["runs"] for g in groups)
    nav = " ".join(
        f'<a href="{"/" if o == "all" else "/?os=" + o}"{" aria-current=page" if o == os_name else ""}>'
        f"{'All systems' if o == 'all' else o}</a>"
        for o in ("all", "macOS", "Windows", "Linux")
    )
    out = [
        '<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">',
        '<meta name="viewport" content="width=device-width,initial-scale=1">',
        "<title>LocalSR Benchmark v4 leaderboard</title>",
        '<meta name="description" content="Community benchmark results for LocalSR: seconds per megapixel on real hardware.">',
        f"<style>{CSS}</style></head><body><main>",
        "<h1>LocalSR Benchmark v4 leaderboard</h1>",
        '<p class="mut">Results that people chose to share from the Benchmark panel in LocalSR. '
        "Nothing here is a demo or an estimate. The score is speed: <strong>higher is better</strong>. "
        "1,000 is a fixed reference score. A score of 2,000 means twice the speed on this test. "
        "Seconds per megapixel (s/MP) is the time to "
        "process one megapixel of input: <strong>lower is better</strong>. Each row is one hardware "
        "combination with the median of its runs.</p>",
        f'<nav aria-label="Operating system">{nav}</nav>',
    ]
    if not groups:
        out.append("<p>No results yet. Run the benchmark in LocalSR and share yours.</p>")
    else:
        out.append(
            f'<p class="mut">{len(groups):,} hardware combination{"" if len(groups) == 1 else "s"} from {total_runs:,} run{"" if total_runs == 1 else "s"}.</p>'
        )
    if groups:
        for bucket in BUCKETS:
            ranked = rank_groups(groups, bucket, os_name)
            title = "Overall" if bucket == "overall" else bucket.upper()
            out.append(f"<h2>{title}</h2>")
            if not ranked:
                out.append('<p class="mut">No results in this category yet.</p>')
                continue
            out.append(
                '<div class="wrap"><table><thead><tr><th class="num">#</th><th>Hardware</th><th>System</th>'
                '<th class="num">Score</th><th>Seconds per MP (lower is better)</th>'
                '<th>LocalSR</th><th class="num">Runs</th></tr></thead><tbody>'
            )
            for g in ranked[:top]:
                hw = g["sub"]["hardware"]
                label = _clip(combo_of(hw), 140)
                times = "; ".join(
                    f"{_e(PRESET_LABELS[w['preset']])} {w['seconds_per_input_mp']:.4g} "
                    f'<span class="mut">({_e(_clip(w["model_id"], 28))})</span>'
                    for w in time_summary(g["sub"], bucket)
                )
                spread = (
                    f' <span class="mut">({g["min"]:,}-{g["max"]:,} overall)</span>'
                    if g["runs"] > 1 and g["min"] != g["max"]
                    else ""
                )
                out.append(
                    f'<tr><td class="num">{g["rank"]}</td><td>{_e(label)}</td>'
                    f"<td>{_e(hw['os'])}{_e(' ' + hw['arch']) if hw['arch'] else ''}</td>"
                    f'<td class="num">{g[bucket]:,}{spread if bucket == "overall" else ""}</td>'
                    f"<td>{times}</td><td>{_e(g['app_version'])}</td>"
                    f'<td class="num">{g["runs"]:,}</td></tr>'
                )
            out.append("</tbody></table></div>")
            if len(ranked) > top:
                out.append(f'<p class="mut">Top {top} of {len(ranked):,} shown.</p>')
    out.append(
        '<p class="mut">Updated '
        + _e(time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now)))
        + ". Uploads are optional, anonymous and only happen when a user presses the share button. "
        "Machine data is self-reported by the app and not independently verified.</p>"
        '<p class="mut">The service stores the submission and time rounded to the hour, '
        "but no IP address or other information about the sender. To request removal, "
        'see <a href="//localsr.com/privacy/">Privacy</a> and describe the hardware; '
        "the app cannot remove a shared result itself.</p>"
        '<p class="mut">This service is part of LocalSR, free software under the GNU AGPL v3. '
        # Scheme-relative, like the Privacy link: the page names no absolute URL.
        f'<a href="{_e(source_url().removeprefix("https:"))}">Its source code</a>.</p>'
        "</main></body></html>"
    )
    return "".join(out)


# ------------------------------------------------------------------- limits


def client_keys(address: str) -> tuple[str, str | None]:
    """What the limiter counts by: an IPv4 address, or the /64 and /48 networks of an IPv6
    address (one home or phone gets a /64, and one allocation can hold many /64s under a /48)."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return (
            "other",
            None,
        )  # never from Caddy; one shared bucket keeps junk from growing the table
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip.version == 4:
        return str(ip), None
    return (
        str(ipaddress.IPv6Network((ip, 64), strict=False)),
        str(ipaddress.IPv6Network((ip, 48), strict=False)),
    )


class Limits:
    """Per-client sliding windows, in memory only; nothing here is ever written down.

    The tables are ordered by last hit, so expired clients are dropped from the front in O(1)
    each, and past `max_clients` the least recently seen client is forgotten (it then starts
    with a fresh budget, which only an attacker with that many networks can arrange)."""

    def __init__(
        self,
        per_client=5,
        per_hour_global=60,
        window=3600.0,
        max_clients=20_000,
        per_ipv6_48: int | None = None,
    ):
        self.per_client, self.per_hour_global, self.window = per_client, per_hour_global, window
        self.max_clients = max_clients
        self.per_ipv6_48 = per_ipv6_48
        self.hits: OrderedDict[str, deque] = OrderedDict()
        self.hits48: OrderedDict[str, deque] = OrderedDict()
        self.lock = threading.Lock()

    def _evict_expired(self, table: OrderedDict[str, deque], cutoff: float) -> None:
        while table:
            oldest = next(iter(table.values()))
            if oldest and oldest[-1] >= cutoff:
                break
            table.popitem(last=False)

    def _bucket_count(self, table: OrderedDict[str, deque], key: str, cutoff: float) -> int:
        q = table.get(key)
        if q is None:
            return 0
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            del table[key]
            return 0
        return len(q)

    def _record(self, table: OrderedDict[str, deque], key: str, now: float) -> None:
        q = table.get(key)
        if q is None:
            while len(table) >= self.max_clients:
                table.popitem(last=False)
            q = table[key] = deque()
        q.append(now)
        table.move_to_end(key)  # the order stays by last hit, which the expiry loop relies on

    def allow(self, client: str, now: float) -> bool:
        key, key48 = client_keys(client)
        cutoff = now - self.window
        # Default /48 cap is 4x per_client (20/h at default 5/h), well below the 60/h global cap
        # so one residential or VPS /48 rotating across /64 subnets cannot exhaust the global hour.
        cap48 = self.per_client * 4 if self.per_ipv6_48 is None else self.per_ipv6_48
        with self.lock:
            self._evict_expired(self.hits, cutoff)
            self._evict_expired(self.hits48, cutoff)
            if self._bucket_count(self.hits, key, cutoff) >= self.per_client:
                return False
            if key48 is not None and self._bucket_count(self.hits48, key48, cutoff) >= cap48:
                return False
            self._record(self.hits, key, now)
            if key48 is not None:
                self._record(self.hits48, key48, now)
            return True


# ------------------------------------------------------------------- server


class App:
    def __init__(
        self,
        store: Store,
        readonly_file: Path | None = None,
        per_client=5,
        per_hour_global=60,
        clock=time.time,
        max_rows=MAX_ROWS,
    ):
        self.store, self.readonly_file, self.clock = store, readonly_file, clock
        self.limits = Limits(per_client, per_hour_global)
        self.global_cap = per_hour_global
        self.max_rows = max_rows
        # (built at, version, groups, data version, rendered). `version` counts accepted inserts;
        # a cache built at version v holds every run accepted up to v. The data version is SQLite's
        # counter of commits by other connections: a hide or delete from the CLI moves it.
        # `rendered` caches encoded responses per (endpoint, allowlisted os) for that snapshot:
        # ("/", os) -> (body, etag), and ("/v1/leaderboard", "all") -> (body, etag, entries_view)
        # where `entries_view` slices the cached `entries` array inside `body` for POST reuse.
        self.cache: tuple[float, int, list, int, dict[tuple[str, str], tuple]] | None = None
        self.version = 0
        self.version_lock = threading.Lock()
        self.rebuild_lock = threading.Lock()

    def read_only(self) -> bool:
        return os.environ.get("LOCALSR_LB_READONLY") == "1" or bool(
            self.readonly_file and self.readonly_file.exists()
        )

    def inserted(self) -> int:
        """Note an accepted insert; returns the version a cache must reach to include it."""
        with self.version_lock:
            self.version += 1
            return self.version

    def _fresh(self, need: int, c):
        return (
            c is not None
            and c[1] >= max(need, self.version)
            and self.clock() - c[0] <= 30
            and c[3] == self.store.data_version()
        )

    def _snapshot(self, need: int = 0):
        c = self.cache
        if not self._fresh(need, c):
            with self.rebuild_lock:
                c = self.cache
                if not self._fresh(need, c):
                    version = self.version  # read first: every run up to it is in the rows
                    data_version = self.store.data_version()
                    c = (self.clock(), version, self.store.groups(), data_version, {})
                    self.cache = c
        return c

    def groups(self, need: int = 0) -> list[dict]:
        """The cached groups, rebuilt by one thread at a time when stale or older than `need`."""
        return self._snapshot(need)[2]

    def _ensure_leaderboard(self, c) -> tuple[bytes, str, memoryview, array]:
        key = ("/v1/leaderboard", "all")
        rendered = c[4]
        hit = rendered.get(key)
        if hit is not None:
            return hit
        with self.rebuild_lock:
            hit = rendered.get(key)
            if hit is None:
                payload = board_payload(c[2], c[0])
                entry_blobs = [
                    json.dumps(e, separators=(",", ":")).encode() for e in payload["entries"]
                ]
                offsets = array("I")
                pos = 1
                for blob in entry_blobs:
                    offsets.append(pos)
                    pos += len(blob) + 1
                entries_bytes = b"[" + b",".join(entry_blobs) + b"]"
                prefix = (
                    '{"message":'
                    + json.dumps(payload["message"], separators=(",", ":"))
                    + ',"entries":'
                ).encode()
                suffix = (
                    ","
                    + json.dumps(
                        {k: v for k, v in payload.items() if k not in ("message", "entries")},
                        separators=(",", ":"),
                    )[1:]
                ).encode()
                body = prefix + entries_bytes + suffix
                etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
                start = len(prefix)
                entries_view = memoryview(body)[start : start + len(entries_bytes)]
                hit = rendered[key] = (body, etag, entries_view, offsets)
        return hit

    def cached_entries(self, need: int = 0) -> tuple[list[dict], memoryview, array]:
        """The cached groups, encoded `entries` slice, and per-entry byte offsets."""
        c = self._snapshot(need)
        _, _, entries_view, offsets = self._ensure_leaderboard(c)
        return c[2], entries_view, offsets

    def cached_response(self, endpoint: str, os_name: str = "all") -> tuple[bytes, str]:
        """The cached (encoded bytes, ETag) for a GET endpoint and allowlisted OS filter."""
        if endpoint == "/v1/leaderboard":
            body, etag, _, _ = self._ensure_leaderboard(self._snapshot())
            return body, etag
        if endpoint != "/":
            raise ValueError(f"unknown cached endpoint {endpoint!r}")
        key = (endpoint, os_name)
        c = self._snapshot()
        rendered = c[4]
        hit = rendered.get(key)
        if hit is not None:
            return hit
        with self.rebuild_lock:
            hit = rendered.get(key)
            if hit is None:
                body = render_page(c[2], os_name, now=c[0]).encode()
                etag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
                hit = rendered[key] = (body, etag)
        return hit


class _DeadlineReader(io.RawIOBase):
    """Socket reads that give up at one absolute deadline, however slowly the bytes arrive."""

    def __init__(self, sock, deadline: float):
        self.sock, self.deadline = sock, deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buf) -> int:
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise TimeoutError("request deadline")
        self.sock.settimeout(min(SOCKET_TIMEOUT, left))
        return self.sock.recv_into(buf)


BUSY = json.dumps({"message": "The leaderboard is busy. Try again in a minute."}).encode()
BUSY_CLOSE_TIMEOUT = 0.025
BUSY_DRAIN_LIMIT = 32 * 1024
BUSY_RESPONSE = (
    b"HTTP/1.0 503 Service Unavailable\r\nContent-Type: application/json\r\n"
    b"Cache-Control: no-store\r\nRetry-After: 30\r\nConnection: close\r\n"
    b"Content-Length: " + str(len(BUSY)).encode() + b"\r\n\r\n" + BUSY
)


class Server(ThreadingHTTPServer):
    """At most `max_handlers` connections at once; the rest get a 503 without a thread."""

    daemon_threads = True
    # socketserver's default listen backlog is 5: a burst of connects past it was reset.
    request_queue_size = 128

    def __init__(self, address, handler, max_handlers: int = MAX_HANDLERS):
        self.slots = threading.BoundedSemaphore(max_handlers)
        super().__init__(address, handler)

    def server_bind(self):
        # HTTPServer.server_bind looks the host name up (socket.getfqdn). The service needs no
        # name: skipping it means it makes no lookups and no outgoing connections at all, which
        # the unit's SystemCallFilter=~connect relies on.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            try:
                # Overflow runs on the accept loop, so sending and draining share one deadline.
                deadline = time.monotonic() + BUSY_CLOSE_TIMEOUT
                request.settimeout(BUSY_CLOSE_TIMEOUT)
                request.sendall(BUSY_RESPONSE)
                # Closing with unread bytes can reset the connection before the client reads the 503.
                request.shutdown(socket.SHUT_WR)
                remaining = BUSY_DRAIN_LIMIT
                while remaining:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        break
                    request.settimeout(left)
                    chunk = request.recv(min(4096, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except OSError:
                pass
            finally:
                self.close_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        """Nothing: socketserver would print a traceback and the peer to stderr (the journal)."""


def make_handler(app: App):
    class Handler(BaseHTTPRequestHandler):
        server_version = "localsr-leaderboard"
        sys_version = ""
        timeout = SOCKET_TIMEOUT

        def setup(self):
            super().setup()
            self.answered = False
            self.rfile.close()
            reader = _DeadlineReader(self.connection, time.monotonic() + REQUEST_DEADLINE)
            self.rfile = io.BufferedReader(reader)

        def send_response(self, code, message=None):
            # Reading may have shortened the timeout; a response gets the normal one.
            self.connection.settimeout(SOCKET_TIMEOUT)
            self.answered = True
            super().send_response(code, message)

        def guarded(self, method):
            try:
                method()
            except (TimeoutError, ConnectionError):  # the client is gone or too slow: quietly
                self.close_connection = True
            except sqlite3.OperationalError:  # locked by the owner CLI past BUSY_TIMEOUT
                self.close_connection = True
                if not self.answered:
                    self.json(
                        503,
                        {"message": "The leaderboard is busy. Try again in a minute."},
                        {"Retry-After": "30", "Cache-Control": "no-store"},
                    )
            except Exception:
                self.close_connection = True
                if not self.answered:
                    try:
                        self.json(500, {"message": "Server error."})
                    except OSError:
                        pass

        def log_message(self, *args):  # no request log: it would carry client addresses
            pass

        def client(self) -> str:
            peer = self.client_address[0]
            if peer in (
                "127.0.0.1",
                "::1",
                "::ffff:127.0.0.1",
            ):  # Caddy on this host sets the real address
                fwds = [h for h in (self.headers.get_all("X-Forwarded-For") or []) if h.strip()]
                if fwds:
                    return fwds[-1].split(",")[-1].strip()[:64]
            return peer

        def send_parts(self, status, parts, ctype: str, extra=None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(sum(len(p) for p in parts)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'",
            )
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                for part in parts:
                    self.wfile.write(part)

        def send(self, status, body: bytes, ctype: str, extra=None):
            self.send_parts(status, (body,), ctype, extra)

        def json(self, status, obj, extra=None):
            self.send(
                status,
                json.dumps(obj, separators=(",", ":")).encode(),
                "application/json",
                {"Cache-Control": "no-store", **(extra or {})},
            )

        def _known_length(self) -> int | None:
            """Valid decimal Content-Length when unambiguous and without Transfer-Encoding."""
            if self.headers.get_all("Transfer-Encoding"):
                return None
            values = self.headers.get_all("Content-Length") or []
            if len(values) != 1:
                return None
            value = values[0].strip(" \t")
            return int(value) if re.fullmatch(r"[0-9]{1,9}", value) else None

        def refuse_post(self, status, obj, extra=None):
            """Answer an early POST refusal without leaving bounded unread bytes to trigger RST."""
            length = self._known_length()
            headers = dict(extra or {})
            if length is not None and length <= MAX_BODY:
                if length:
                    self.rfile.read(length)
            else:
                self.close_connection = True
                headers["Connection"] = "close"
            self.json(status, obj, headers)

        def url(self):
            """The parsed request target, or None after answering 400 for one urlsplit refuses."""
            try:
                return urlsplit(self.path)
            except ValueError:
                if self.command == "POST":
                    self.refuse_post(400, {"message": "Bad request."})
                else:
                    self.json(400, {"message": "Bad request."})
                return None

        def body_length(self):
            """The body size from exactly one decimal Content-Length, or None after answering."""
            if self.headers.get_all("Transfer-Encoding"):
                self.refuse_post(411, {"message": "Send the body with Content-Length."})
                return None
            values = self.headers.get_all("Content-Length") or []
            if not values:
                self.refuse_post(411, {"message": "Content-Length required."})
                return None
            value = values[0].strip(" \t")
            if len(values) != 1 or not re.fullmatch(r"[0-9]{1,9}", value):
                self.refuse_post(400, {"message": "Bad Content-Length."})
                return None
            return int(value)

        def do_HEAD(self):
            self.do_GET()

        def do_GET(self):
            self.guarded(self.get)

        def do_POST(self):
            self.guarded(self.post)

        def send_cached(self, body: bytes, etag: str, ctype: str):
            if self.not_modified(etag):
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Cache-Control", "public, max-age=60")
                self.end_headers()
                return
            self.send(200, body, ctype, {"ETag": etag, "Cache-Control": "public, max-age=60"})

        def get(self):
            url = self.url()
            if url is None:
                return
            q = parse_qs(url.query)
            if url.path == "/healthz":
                return self.json(200, {"ok": True, "read_only": app.read_only()})
            if url.path == "/source":
                return self.json(200, {"licence": "AGPL-3.0-only", "source": source_url()})
            if url.path == "/v1/leaderboard":
                body, etag = app.cached_response("/v1/leaderboard")
                return self.send_cached(body, etag, "application/json")
            if url.path == "/":
                os_name = q.get("os", ["all"])[0]
                if os_name not in ("all", "macOS", "Windows", "Linux"):
                    os_name = "all"
                body, etag = app.cached_response("/", os_name)
                return self.send_cached(body, etag, "text/html; charset=utf-8")
            self.json(404, {"message": "not found"})

        def not_modified(self, etag: str) -> bool:
            """If-None-Match: `*`, or a comma list of tags, weak (W/) or strong."""
            header = self.headers.get("If-None-Match", "").strip()
            if header == "*":
                return True
            tags = (t.strip() for t in header.split(","))
            return etag in (t[2:] if t.startswith("W/") else t for t in tags)

        def post(self):
            url = self.url()
            if url is None:
                return
            path = url.path
            if path not in ("/v1/submissions", "/v1/leaderboard"):
                return self.refuse_post(404, {"message": "not found"})
            if app.read_only():
                return self.refuse_post(503, {"message": "The leaderboard is read-only right now."})
            ctype = self.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if ctype != "application/json":
                return self.refuse_post(415, {"message": "JSON only."})
            length = self.body_length()
            if length is None:
                return
            if length > MAX_BODY:
                return self.refuse_post(413, {"message": "Submission too large."})
            now = app.clock()
            if not app.limits.allow(self.client(), now):
                return self.refuse_post(
                    429,
                    {"message": "Too many submissions. Try again later."},
                    {"Retry-After": "3600", "Cache-Control": "no-store"},
                )
            raw = self.rfile.read(length)
            if len(raw) != length:
                return self.json(400, {"message": "The body is shorter than its Content-Length."})
            try:
                sub = validate(json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys))
            except (Invalid, ValueError, RecursionError) as error:
                return self.json(422, {"message": f"Rejected: {error}"})
            status = app.store.add(sub, now, app.global_cap, app.read_only, app.max_rows)
            if status == "full":
                return self.json(
                    503,
                    {"message": "The leaderboard is full right now. Try again later."},
                    {"Retry-After": "3600", "Cache-Control": "no-store"},
                )
            if status == "read_only":
                return self.json(503, {"message": "The leaderboard is read-only right now."})
            if status == "busy":
                return self.json(
                    429,
                    {"message": "The leaderboard is busy. Try again later."},
                    {"Retry-After": "3600", "Cache-Control": "no-store"},
                )
            # A new run needs a cache that includes it; a repeated run reuses the cache.
            groups, entries_view, offsets = app.cached_entries(
                app.inserted() if status == "added" else 0
            )
            group_id = "comm-" + hashlib.sha1(group_key(sub).encode()).hexdigest()[:12]
            if any(g["id"] == group_id for g in groups):
                place = placement(groups, group_id)
                entries_parts = (entries_view,)
            else:
                # A hidden duplicate must look the same as a visible one without mutating the cache.
                syn = _synthetic_group(sub, group_id)
                place = placement(groups, group_id, fallback=syn)
                syn_key = _board_sort_key(syn)
                idx = sum(1 for g in groups if _board_sort_key(g) < syn_key)
                syn_blob = json.dumps(entry_json(syn), separators=(",", ":")).encode()
                entries_parts = _splice_entry_parts(entries_view, offsets, idx, syn_blob)
            head = {
                # The same words for a new and a repeated run, so nobody can probe what is stored.
                "message": "Thanks. Your result is on the leaderboard.",
                **place,
                "leaderboard_url": PUBLIC_URL,
            }
            prefix = json.dumps(head, separators=(",", ":")).encode()[:-1] + b',"entries":'
            self.send_parts(
                200,
                (prefix, *entries_parts, b"}"),
                "application/json",
                {"Cache-Control": "no-store"},
            )

        do_PUT = do_DELETE = do_PATCH = lambda self: self.json(
            405, {"message": "method not allowed"}, {"Allow": "GET, HEAD, POST"}
        )

    return Handler


def no_core_dumps() -> bool:
    """On Linux, mark the process non-dumpable: no core file with stored runs or request data,
    whatever the system's core handler, and no ptrace or /proc/<pid>/mem by the same user."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        PR_SET_DUMPABLE = 4
        return libc.prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


def serve(args) -> None:
    no_core_dumps()
    store = Store(args.db)
    app = App(
        store,
        Path(args.read_only_file) if args.read_only_file else None,
        args.per_client,
        args.per_hour,
        max_rows=args.max_rows,
    )
    server = Server((args.host, args.port), make_handler(app), args.max_handlers)
    print(f"localsr-leaderboard on {args.host}:{args.port}", file=sys.stderr, flush=True)
    server.serve_forever()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--db", required=True)
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8794)
    s.add_argument("--read-only-file", help="while this file exists, submissions are refused")
    s.add_argument(
        "--max-handlers", type=int, default=MAX_HANDLERS, help="connections handled at once"
    )
    s.add_argument("--per-client", type=int, default=5, help="submissions per client and hour")
    s.add_argument(
        "--per-hour", type=int, default=60, help="accepted submissions per clock hour, all clients"
    )
    s.add_argument(
        "--max-rows",
        type=int,
        default=MAX_ROWS,
        help="stored runs (hidden ones too) before new runs are refused as full",
    )
    for name, text in (
        ("list", "show runs whose hardware label contains TEXT (ids for hide and delete)"),
        ("hide", "hide runs by id; they stay in the file"),
        ("unhide", "show hidden runs again"),
        ("delete", "delete runs by id for good"),
    ):
        c = sub.add_parser(name, help=text)
        c.add_argument("--db", required=True)
        c.add_argument(
            "items", nargs="+" if name != "list" else "?", help="TEXT" if name == "list" else "ids"
        )
        if name == "list":
            c.add_argument("--oldest", action="store_true", help="oldest runs first")
    a = p.parse_args(argv)
    if a.cmd == "serve":
        serve(a)
        return 0
    store = Store(a.db)
    if a.cmd == "list":
        for r in store.find(a.items or "", a.oldest):
            print(
                f"{r[0]}\t{time.strftime('%Y-%m-%d %H:00', time.gmtime(r[1]))}\t{'HIDDEN' if r[2] else 'shown'}\t{r[3]}\t{r[5]}\t{r[6]}"
            )
        return 0
    ids = [int(i) for i in a.items]
    try:
        n = {
            "hide": lambda: store.set_hidden(ids, 1),
            "unhide": lambda: store.set_hidden(ids, 0),
            "delete": lambda: store.delete(ids),
        }[a.cmd]()
    except (Scrub, sqlite3.OperationalError) as error:
        print(f"{a.cmd}: not finished ({error}). Run the same command again.", file=sys.stderr)
        return 1
    print(f"{a.cmd}: {n} run(s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
