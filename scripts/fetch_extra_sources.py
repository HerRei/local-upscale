#!/usr/bin/env python3
"""Download the extra corresponding sources a platform's worker needs.

``packaging/extra-sources.json`` records, for copyleft libraries that third-party wheels
bundle (LibRaw in rawpy, libquadmath in NumPy's OpenBLAS), the exact source archive, its
SHA-256 and the platforms it applies to. This fetches the entries for one platform into a
directory, refuses any archive whose digest differs, and prints the matching
``--extra-source NAME=PATH`` arguments for ``build_source_bundle.py``, one per line.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "packaging" / "extra-sources.json"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def entries_for(platform: str, registry: dict) -> list[tuple[str, dict]]:
    """The registry entries for ``platform``, as (extra-source name, entry) pairs."""
    selected = [
        (entry.get("extra_source", key), entry)
        for key, entry in registry["sources"].items()
        if platform in entry["platforms"]
    ]
    seen: set[str] = set()
    for name, _ in selected:
        if name in seen:
            raise ValueError(f"duplicate extra-source {name!r} registered for {platform}")
        seen.add(name)
    return selected


DOWNLOAD_ATTEMPTS = 4


def _download(
    request: urllib.request.Request,
    partial: Path,
    *,
    attempts: int = DOWNLOAD_ATTEMPTS,
    sleep=time.sleep,
) -> None:
    """Download to ``partial``, retrying a dropped connection (CI saw WinError 10054 resets).

    The SHA-256 check in ``fetch`` still decides whether the bytes are right."""
    for attempt in range(1, attempts + 1):
        try:
            with (
                urllib.request.urlopen(request, timeout=300) as response,
                partial.open("wb") as out,
            ):
                shutil.copyfileobj(response, out)
            return
        except (urllib.error.URLError, ConnectionError, TimeoutError) as error:
            partial.unlink(missing_ok=True)
            if attempt == attempts:
                raise
            print(f"download failed ({error}); retry {attempt}/{attempts - 1}", file=sys.stderr)
            sleep(5 * attempt)


def fetch(entry: dict, destination: Path) -> Path:
    destination.mkdir(parents=True, exist_ok=True)
    target = destination / entry["url"].rsplit("/", 1)[-1]
    if target.is_file() and sha256(target) == entry["sha256"]:
        return target
    partial = target.with_name(target.name + ".partial")
    request = urllib.request.Request(entry["url"], headers={"User-Agent": "LocalSR-build/1"})
    _download(request, partial)
    actual = sha256(partial)
    if actual != entry["sha256"]:
        partial.unlink()
        raise SystemExit(f"{entry['url']} has SHA-256 {actual}, expected {entry['sha256']}")
    partial.replace(target)
    return target


def verify_local(
    platform: str,
    sources: dict[str, Path],
    registry: dict | None = None,
) -> dict[str, Path]:
    """Verify local extra-source archives against the registry without downloading."""
    if registry is None:
        registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    selected = entries_for(platform, registry)
    if not selected:
        raise SystemExit(f"no extra sources are registered for {platform}")
    expected_names = {name for name, _ in selected}
    extra = sorted(set(sources) - expected_names)
    if extra:
        raise SystemExit(f"unexpected extra source(s) for {platform}: {', '.join(extra)}")
    verified: dict[str, Path] = {}
    for name, entry in selected:
        if name not in sources:
            raise SystemExit(f"missing extra source {name!r} for {platform}")
        path = Path(sources[name])
        expected_filename = entry["url"].rsplit("/", 1)[-1]
        if not path.is_file():
            raise SystemExit(f"extra source {name!r} is missing: {path}")
        if path.name != expected_filename:
            raise SystemExit(
                f"extra source {name!r} ({path.name}) does not match expected {expected_filename}"
            )
        actual = sha256(path)
        if actual != entry["sha256"]:
            raise SystemExit(f"{path} has SHA-256 {actual}, expected {entry['sha256']}")
        verified[name] = path
    return verified


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--platform", required=True, help="for example linux-x86_64")
    parser.add_argument("--destination", type=Path)
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Verify existing local archives against extra-sources.json without downloading",
    )
    parser.add_argument(
        "--extra-source",
        action="append",
        metavar="NAME=PATH",
        help="Local archive to verify with --verify-only (repeatable)",
    )
    arguments = parser.parse_args(argv)
    registry = json.loads(REGISTRY.read_text(encoding="utf-8"))
    if arguments.verify_only:
        if arguments.extra_source:
            sources: dict[str, Path] = {}
            for item in arguments.extra_source:
                if "=" not in item:
                    raise SystemExit(f"invalid --extra-source value {item!r}, expected NAME=PATH")
                name, raw_path = item.split("=", 1)
                if name in sources:
                    raise SystemExit(f"duplicate --extra-source {name!r}")
                sources[name] = Path(raw_path)
        elif arguments.destination is not None:
            selected = entries_for(arguments.platform, registry)
            sources = {
                name: arguments.destination / entry["url"].rsplit("/", 1)[-1]
                for name, entry in selected
            }
        else:
            parser.error("--verify-only requires --extra-source or --destination")
        verified = verify_local(arguments.platform, sources, registry)
        for name, path in verified.items():
            print(f"--extra-source={name}={path}")
        return 0
    if arguments.destination is None:
        parser.error("--destination is required unless --verify-only is used")
    selected = entries_for(arguments.platform, registry)
    if not selected:
        raise SystemExit(f"no extra sources are registered for {arguments.platform}")
    for name, entry in selected:
        path = fetch(entry, arguments.destination / name)
        print(f"--extra-source={name}={path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
