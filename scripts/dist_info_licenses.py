#!/usr/bin/env python3
"""Keep wheel dist-info third-party license files under Win32 MAX_PATH limits.

PyTorch wheels carry ~60 third-party license texts nested deeply under
``torch-*.dist-info/licenses/third_party/...``. Dropping them removes required
BSD-3/MIT/Apache-2.0 notices from both the frozen worker and the corresponding
source bundle. Instead of dropping them, flatten deep dist-info license paths
into short, deterministic, case-insensitively unique filenames inside
``<dist-info>/licenses/third-party/`` while preserving each file's original
license prefix (``LICENSE``, ``COPYING``, ``NOTICE``, etc.) so
``build_source_bundle.py`` collects all of them.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from pathlib import PurePosixPath

MAX_DEST_LEN = 105
_SAFE_SLUG = re.compile(r"[^A-Za-z0-9._-]+")


def _needs_flattening(dest_name: str, *, max_dest_len: int) -> bool:
    parts = dest_name.split("/")
    if not parts or not parts[0].endswith(".dist-info"):
        return False
    if "/licenses/third_party/" in dest_name or dest_name.endswith("/licenses/third_party"):
        return True
    if "licenses" in parts[1:] and dest_name.count("/") > 3:
        return True
    return len(dest_name) > max_dest_len


def _split_license_filename(filename: str) -> tuple[str, str]:
    if "." not in filename:
        return filename, ""
    stem, rest = filename.split(".", 1)
    return stem, f".{rest}"


def _flattened_dest(
    dist_info: str,
    rel_inside_dist: str,
    *,
    max_dest_len: int,
    seen_lower: set[str],
) -> str:
    rel_path = PurePosixPath(rel_inside_dist)
    filename = rel_path.name
    parent_parts = list(rel_path.parent.parts)
    # Strip leading "licenses" and "third_party" segments because the target folder
    # is already "<dist-info>/licenses/third-party/".
    if parent_parts and parent_parts[0] == "licenses":
        parent_parts = parent_parts[1:]
    if parent_parts and parent_parts[0] in ("third_party", "third-party"):
        parent_parts = parent_parts[1:]

    prefix = f"{dist_info}/licenses/third-party/"
    stem, ext = _split_license_filename(filename)
    raw_slug = "-".join(part for part in parent_parts if part and part != ".")
    slug = _SAFE_SLUG.sub("-", raw_slug).strip("-")
    digest = hashlib.sha256(rel_inside_dist.encode("utf-8")).hexdigest()[:8]

    def build_name(slug_part: str, suffix: str = "") -> str:
        pieces = [stem]
        if slug_part:
            pieces.append(slug_part)
        if suffix:
            pieces.append(suffix)
        return f"{prefix}{'-'.join(pieces)}{ext}"

    candidate = build_name(slug)
    if len(candidate) > max_dest_len or candidate.lower() in seen_lower:
        budget = max_dest_len - len(prefix) - len(stem) - len(ext) - len(digest) - 2
        short_slug = slug[: max(0, budget)].rstrip("-._")
        candidate = build_name(short_slug, digest)

    counter = 1
    while candidate.lower() in seen_lower:
        extra = f"{digest}-{counter}"
        budget = max_dest_len - len(prefix) - len(stem) - len(ext) - len(extra) - 2
        short_slug = slug[: max(0, budget)].rstrip("-._")
        candidate = build_name(short_slug, extra)
        counter += 1

    return candidate


def flatten_dist_info_license_entries(
    entries: Iterable[tuple[str, str, str]],
    *,
    max_dest_len: int = MAX_DEST_LEN,
) -> list[tuple[str, str, str]]:
    """Remap deeply nested dist-info license entries to short flat paths."""
    result: list[tuple[str, str, str]] = []
    seen_lower: set[str] = set()
    for dest_raw, src_path, typecode in entries:
        dest = dest_raw.replace("\\", "/")
        if _needs_flattening(dest, max_dest_len=max_dest_len):
            dist_info, _, rel = dest.partition("/")
            dest = _flattened_dest(
                dist_info,
                rel,
                max_dest_len=max_dest_len,
                seen_lower=seen_lower,
            )
        seen_lower.add(dest.lower())
        result.append((dest, src_path, typecode))
    return result
