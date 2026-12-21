"""Persistent, size-bounded exact conditioning cache for text-only native sd-cli edits.

Native ``sd-cli`` edits run in disposable guarded child processes so cancellation, memory
pressure, or worker exit immediately releases multi-GB GGUF weights. Because each process is
one-shot, ``sd-cli``'s own in-process ``--conditioning-cache-size`` cannot survive across
edits. For verified text-only distilled families (currently FLUX.2 klein, where reference
images enter through the VAE rather than the text encoder and ``cfg_scale == 1.0``), this
module encodes the prompt once via ``sd-cli --mode dgl`` under the same edit guard, stores
the exact float32 ``crossattn`` tensor in ``SDCOND1`` format on disk with strict LRU/byte
bounds and file-stamp invalidation, and passes ``--cond-file`` to subsequent edits so the
text encoder is neither loaded nor executed on cache hits (bit-identical output).

Approximate step-skipping caches (``--cache-mode``, MagCache) remain disabled.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import struct
import threading
from pathlib import Path
from typing import Any

import numpy as np

from localsr.core.edit_memory import GIB, EditPlan
from localsr.core.output_writer import default_work_directory

SDCOND1_MAGIC = b"SDCOND1\x00"
SDCOND1_HEADER = struct.Struct("<8sqq")
SDCOND1_MAX_AXIS = 65536

EDIT_COND_CACHE_ENV = "LOCALSR_EDIT_CONDITIONING_CACHE"
EDIT_COND_CACHE_DIR_ENV = "LOCALSR_EDIT_CONDITIONING_CACHE_DIR"
EDIT_COND_CACHE_MAX_ENTRIES_ENV = "LOCALSR_EDIT_CONDITIONING_CACHE_MAX_ENTRIES"
EDIT_COND_CACHE_MAX_BYTES_ENV = "LOCALSR_EDIT_CONDITIONING_CACHE_MAX_BYTES"

DEFAULT_MAX_ENTRIES = 8
DEFAULT_MAX_BYTES = 256 * 1024 * 1024  # 256 MiB (~16 FLUX.2 entries at 15.7 MiB each)
_FALSE_ENV = frozenset({"0", "false", "no", "off"})

# Verified text-only distilled families whose prompt conditioning is independent of the
# reference image and image dimensions (measured bit-exact on sd-cli f036d77). Vision-bearing
# families (Qwen, Mage-Flow, FLUX.3) are intentionally excluded.
EXACT_TEXT_ONLY_DGL_FAMILIES: dict[str, str] = {
    "flux2-klein-4b": "flux2_klein",
    "flux2-klein": "flux2_klein",
}

_CACHE_LOCK = threading.Lock()
_SESSION_CACHE: EditConditioningCache | None = None
_SESSION_CACHE_KEY: tuple[Path, int, int] | None = None


def conditioning_cache_enabled() -> bool:
    """Whether the persistent exact DGL conditioning cache is enabled (default ON)."""
    raw = os.environ.get(EDIT_COND_CACHE_ENV)
    if raw is not None and raw.strip() != "":
        return raw.strip().lower() not in _FALSE_ENV
    return True


def default_cache_dir() -> Path:
    override = os.environ.get(EDIT_COND_CACHE_DIR_ENV)
    if override and override.strip():
        return Path(override.strip()).expanduser()
    return default_work_directory().parent / "edit-conditioning-cache"


def _int_env(name: str, default: int, *, minimum: int = 1) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return max(minimum, int(raw.strip()))
    except ValueError:
        return default


def encode_sdcond1(array: np.ndarray) -> bytes:
    """Encode a 2D float32 ``[tokens, dim]`` cross-attention array into ``SDCOND1`` bytes."""
    arr = np.ascontiguousarray(array, dtype="<f4")
    if arr.ndim != 2:
        raise ValueError(f"Expected 2D crossattn tensor, got shape {arr.shape}")
    tokens, dim = int(arr.shape[0]), int(arr.shape[1])
    if not (0 < dim <= SDCOND1_MAX_AXIS and 0 < tokens <= SDCOND1_MAX_AXIS):
        raise ValueError(f"Conditioning tensor shape out of bounds: {(tokens, dim)}")
    return SDCOND1_HEADER.pack(SDCOND1_MAGIC, dim, tokens) + arr.tobytes()


def validate_sdcond1_file(path: Path) -> bool:
    """Verify ``SDCOND1`` magic, dimension bounds, and exact byte length."""
    try:
        size = path.stat().st_size
        if size < SDCOND1_HEADER.size:
            return False
        with path.open("rb") as handle:
            header = handle.read(SDCOND1_HEADER.size)
        if len(header) != SDCOND1_HEADER.size:
            return False
        magic, dim, tokens = SDCOND1_HEADER.unpack(header)
        if magic != SDCOND1_MAGIC:
            return False
        if not (0 < dim <= SDCOND1_MAX_AXIS and 0 < tokens <= SDCOND1_MAX_AXIS):
            return False
        return size == SDCOND1_HEADER.size + dim * tokens * 4
    except OSError:
        return False


def make_cache_key(
    *,
    family: str,
    text_encoder: Path,
    runtime: Path,
    te_backend: str,
    offload: bool,
    prompt: str,
    flash_attn_mode: str = "on",
) -> str:
    """Deterministic SHA-256 cache key invalidated by weight/runtime/backend/prompt changes."""
    dgl_family = EXACT_TEXT_ONLY_DGL_FAMILIES.get(family)
    if dgl_family is None:
        raise ValueError(f"Family {family!r} is not eligible for text-only conditioning cache.")
    te_resolved = text_encoder.resolve()
    rt_resolved = runtime.resolve()
    te_stat = te_resolved.stat()
    rt_stat = rt_resolved.stat()
    payload = {
        "version": "sdcond1-v1",
        "dgl_family": dgl_family,
        "text_encoder_path": str(te_resolved),
        "text_encoder_size": int(te_stat.st_size),
        "text_encoder_mtime_ns": int(te_stat.st_mtime_ns),
        "runtime_path": str(rt_resolved),
        "runtime_size": int(rt_stat.st_size),
        "runtime_mtime_ns": int(rt_stat.st_mtime_ns),
        "te_backend": str(te_backend),
        "offload": bool(offload),
        "flash_attn_mode": str(flash_attn_mode),
        "prompt": str(prompt),
    }
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_dgl_encode_command(
    runtime: Path,
    *,
    family: str,
    text_encoder: Path,
    prompt: str,
    te_backend: str,
    plan: EditPlan,
    work: Path,
    out_npy: Path,
) -> list[str]:
    """Write a static DGL prompt-encoding script into ``work`` and return the ``sd-cli`` command."""
    dgl_family = EXACT_TEXT_ONLY_DGL_FAMILIES[family]
    params_backend = "disk" if plan.offload else ""
    script_path = work / "encode_cond.dgl"
    script_path.write_text(
        "# version: 0.0.0\n"
        "var {\n"
        '    text_path = ""\n'
        '    prompt = ""\n'
        "}\n"
        "\n"
        "fn main() {\n"
        "    text = load_text_encoder("
        f'text_path, family = "{dgl_family}", backend = "{te_backend}", '
        f'params_backend = "{params_backend}", flash_attn_mode = "on")\n'
        "    encoded = encode_prompt(text, prompt, width = 256, height = 256)\n"
        "    return {crossattn = encoded.crossattn}\n"
        "}\n",
        encoding="utf-8",
    )
    safe_prompt = prompt.replace("\x00", "")
    return [
        str(runtime),
        "--mode",
        "dgl",
        "--script",
        str(script_path),
        "--dgl-arg",
        f"text_path={text_encoder}",
        "--dgl-arg",
        f"prompt={safe_prompt}",
        "--autodl",
        "off",
        "--run-once",
        "on",
        "--mmap",
        "--disable-prefetch",
        "--max-vram",
        f"{plan.gpu_budget / GIB:.2f}",
        "--conditioning-cache-size",
        "0",
        "--tensor",
        "crossattn",
        str(out_npy),
    ]


class EditConditioningCache:
    """Thread-safe, LRU-evicted, byte-bounded on-disk cache of ``SDCOND1`` prompt tensors."""

    def __init__(
        self,
        directory: Path | None = None,
        *,
        max_entries: int | None = None,
        max_bytes: int | None = None,
    ) -> None:
        self.directory = Path(directory) if directory is not None else default_cache_dir()
        self.max_entries = (
            max(1, int(max_entries))
            if max_entries is not None
            else _int_env(EDIT_COND_CACHE_MAX_ENTRIES_ENV, DEFAULT_MAX_ENTRIES)
        )
        self.max_bytes = (
            max(1, int(max_bytes))
            if max_bytes is not None
            else _int_env(EDIT_COND_CACHE_MAX_BYTES_ENV, DEFAULT_MAX_BYTES)
        )
        self._lock = threading.Lock()

    def _entry_path(self, key: str) -> Path:
        return self.directory / f"{key}.sdcond"

    def get(self, key: str) -> Path | None:
        with self._lock:
            path = self._entry_path(key)
            if not path.is_file():
                return None
            if not validate_sdcond1_file(path):
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                return None
            try:
                os.utime(path, None)
            except OSError:
                pass
            return path

    def put_bytes(self, key: str, payload: bytes) -> Path:
        if len(payload) > self.max_bytes:
            raise ValueError("Conditioning entry exceeds cache byte limit.")
        with self._lock:
            self.directory.mkdir(parents=True, exist_ok=True)
            target = self._entry_path(key)
            tmp = self.directory / f".{key}.{os.getpid()}.{threading.get_ident()}.tmp"
            try:
                tmp.write_bytes(payload)
                os.replace(tmp, target)
            except BaseException:
                try:
                    tmp.unlink(missing_ok=True)
                except OSError:
                    pass
                raise
            self._enforce_bounds(keep=target.name)
            return target

    def put_from_npy(self, key: str, npy_path: Path) -> Path:
        arr = np.load(npy_path, allow_pickle=False)
        return self.put_bytes(key, encode_sdcond1(arr))

    def invalidate(self, key: str) -> bool:
        with self._lock:
            path = self._entry_path(key)
            try:
                path.unlink()
                return True
            except FileNotFoundError:
                return False
            except OSError:
                return False

    def clear(self) -> int:
        with self._lock:
            if not self.directory.is_dir():
                return 0
            removed = 0
            for candidate in self.directory.glob("*.sdcond"):
                try:
                    candidate.unlink()
                    removed += 1
                except OSError:
                    continue
            return removed

    def stats(self) -> dict[str, int]:
        with self._lock:
            entries = self._scan_entries()
            return {
                "entries": len(entries),
                "bytes": sum(size for _, _, size in entries),
                "max_entries": self.max_entries,
                "max_bytes": self.max_bytes,
            }

    def _scan_entries(self) -> list[tuple[int, Path, int]]:
        if not self.directory.is_dir():
            return []
        entries: list[tuple[int, Path, int]] = []
        for candidate in self.directory.glob("*.sdcond"):
            try:
                st = candidate.stat()
            except OSError:
                continue
            entries.append((st.st_mtime_ns, candidate, st.st_size))
        entries.sort(key=lambda item: item[0])
        return entries

    def _enforce_bounds(self, *, keep: str = "") -> None:
        entries = self._scan_entries()
        total_bytes = sum(size for _, _, size in entries)
        count = len(entries)
        for _mtime, candidate, size in entries:
            if count <= self.max_entries and total_bytes <= self.max_bytes:
                break
            if candidate.name == keep:
                continue
            try:
                candidate.unlink(missing_ok=True)
            except OSError:
                continue
            count -= 1
            total_bytes -= size


def session_conditioning_cache() -> EditConditioningCache:
    """Return the process-wide persistent conditioning cache, honoring env overrides."""
    global _SESSION_CACHE, _SESSION_CACHE_KEY
    directory = default_cache_dir()
    max_entries = _int_env(EDIT_COND_CACHE_MAX_ENTRIES_ENV, DEFAULT_MAX_ENTRIES)
    max_bytes = _int_env(EDIT_COND_CACHE_MAX_BYTES_ENV, DEFAULT_MAX_BYTES)
    key = (directory, max_entries, max_bytes)
    with _CACHE_LOCK:
        if _SESSION_CACHE is None or _SESSION_CACHE_KEY != key:
            _SESSION_CACHE = EditConditioningCache(
                directory=directory, max_entries=max_entries, max_bytes=max_bytes
            )
            _SESSION_CACHE_KEY = key
        return _SESSION_CACHE


def stage_cond_file(cached: Path, destination: Path) -> Path:
    """Hardlink (or copy across filesystems) ``cached`` into ``work`` so eviction cannot race."""
    try:
        destination.unlink(missing_ok=True)
        os.link(cached, destination)
        return destination
    except OSError:
        shutil.copyfile(cached, destination)
        return destination


def can_use_conditioning_cache(
    runtime: Path,
    model: dict[str, Any],
    files: dict[str, Path],
    cfg_scale: float,
    *,
    runtime_supports_cond_file: bool,
) -> bool:
    """Whether this edit qualifies for exact persistent text-only conditioning reuse."""
    if not conditioning_cache_enabled() or not runtime_supports_cond_file:
        return False
    if str(model.get("family", "")) not in EXACT_TEXT_ONLY_DGL_FAMILIES:
        return False
    if "text_encoder" not in files or "vision" in files or "lora" in files:
        return False
    return abs(float(cfg_scale) - 1.0) < 1e-6
