"""Names of video features the engine lists in its engine_info, kept apart from the modules
that use them so the handshake reads them without loading the media runtime (PyAV)."""

import importlib.metadata
import importlib.util
import json
import os
import sys
import threading
from pathlib import Path

# 10-bit SDR export (media_codecs).
HIGH_DEPTH_SDR_FEATURE = "video_high_depth_sdr"
# AV1 film grain synthesis on export (media_codecs).
AV1_FILM_GRAIN_FEATURE = "video_av1_film_grain"
# Image sequences written or read by a video job (image_sequence).
SEQUENCE_OUTPUT_FEATURE = "video_sequence_output"
SEQUENCE_INPUT_FEATURE = "video_sequence_input"

# Where the answers of the media runtime's checks are kept between engine starts.
PROBE_CACHE_ENV = "LOCALSR_PROBE_CACHE"
# FFmpeg's inverse telecine (fieldmatch + decimate), its interlace detector (idet) and copy,
# which the scan check puts before idet so idet sees frames of one row stride (G9). All four
# are LGPL-2.1-or-later in FFmpeg 8.1.2 and listed in packaging/ffmpeg/codec-policy.json; a
# media runtime built without them offers neither Film nor the scan check.
INVERSE_TELECINE_FILTERS = ("fieldmatch", "decimate", "idet", "copy")


def probe_cache_path() -> Path:
    override = os.environ.get(PROBE_CACHE_ENV)
    if override:
        return Path(override)
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches" / "LocalSR"
    elif sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "LocalSR"
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME", Path.home() / ".cache")) / "LocalSR"
    return base / "media-runtime.json"


def _media_runtime_key() -> str | None:
    """The engine and PyAV build the answers belong to: paths, sizes and times of the engine's
    executable and of PyAV's package, and PyAV's version. An update changes them.

    A packaged engine (PyInstaller) keeps PyAV's modules in its own folder without the
    package's files (find_spec names an __init__.py that is not on disk): there the engine's
    executable, which every build replaces, and PyAV's version name the build."""
    paths = [sys.executable]
    if not getattr(sys, "frozen", False):
        spec = importlib.util.find_spec("av")
        if spec is None or not spec.origin:
            return None
        paths.append(spec.origin)
    parts = []
    for path in paths:
        try:
            stat = os.stat(path)
        except OSError:
            return None
        parts.append(f"{os.path.realpath(path)}:{stat.st_size}:{stat.st_mtime_ns}")
    try:
        parts.append(importlib.metadata.version("av"))
    except importlib.metadata.PackageNotFoundError:
        parts.append("")
    return "|".join(parts)


def _ask_media_runtime() -> bool:
    import av.filter

    return set(INVERSE_TELECINE_FILTERS) <= set(av.filter.filters_available)


def inverse_telecine_available() -> bool:
    """Whether the media runtime has FFmpeg's fieldmatch, decimate, idet and copy.

    The answer is kept for the engine's build of PyAV (_media_runtime_key), so an engine start
    finds it without loading PyAV (0.2 s); another build is asked again, and one that cannot
    be named is asked every time.
    """
    key = _media_runtime_key()
    if key is None:
        return _ask_media_runtime()
    path = probe_cache_path()
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        if kept.get("key") == key and isinstance(kept.get("inverse_telecine"), bool):
            return kept["inverse_telecine"]
    except (OSError, ValueError, AttributeError):
        pass
    available = _ask_media_runtime()
    # Diagnosis and the handshake may ask at once, each on a thread of its own.
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(
            json.dumps({"key": key, "inverse_telecine": available}), encoding="utf-8"
        )
        os.replace(temporary, path)
    except OSError:
        # Windows refuses the replace while the other thread replaces the same file.
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass
    return available
