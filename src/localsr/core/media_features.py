"""Names of video features the engine lists in its engine_info, kept apart from the modules
that use them so the handshake reads them without loading the media runtime (PyAV)."""

import importlib.metadata
import importlib.util
import json
import os
import sys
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
# FFmpeg's inverse telecine (fieldmatch + decimate) and its interlace detector (idet). All
# three are LGPL-2.1-or-later in FFmpeg 8.1.2 and listed in packaging/ffmpeg/codec-policy.json;
# a media runtime built without them offers neither Film nor the scan check.
INVERSE_TELECINE_FILTERS = ("fieldmatch", "decimate", "idet")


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
    executable and of PyAV's package, and PyAV's version. An update changes them."""
    spec = importlib.util.find_spec("av")
    if spec is None or not spec.origin:
        return None
    parts = []
    for path in (sys.executable, spec.origin):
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


def inverse_telecine_available() -> bool:
    """Whether the media runtime has FFmpeg's fieldmatch, decimate and idet.

    The answer is kept for the engine's build of PyAV (_media_runtime_key), so an engine start
    finds it without loading PyAV (0.2 s); another build is asked again.
    """
    key = _media_runtime_key()
    if key is None:
        return False
    path = probe_cache_path()
    try:
        kept = json.loads(path.read_text(encoding="utf-8"))
        if kept.get("key") == key and isinstance(kept.get("inverse_telecine"), bool):
            return kept["inverse_telecine"]
    except (OSError, ValueError, AttributeError):
        pass
    import av.filter

    available = set(INVERSE_TELECINE_FILTERS) <= set(av.filter.filters_available)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
        temporary.write_text(
            json.dumps({"key": key, "inverse_telecine": available}), encoding="utf-8"
        )
        os.replace(temporary, path)
    except OSError:
        pass
    return available
