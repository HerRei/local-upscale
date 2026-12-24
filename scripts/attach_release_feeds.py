#!/usr/bin/env python3
"""Attach the update feeds to the GitHub release, the app's second feed host.

When localsr.com cannot be reached, the app reads its update feed and the engine catalog
from `https://github.com/HerRei/local-upscale/releases/latest/download/<channel>.json`
(`DEFAULT_FALLBACK_FEED` in desktop/src-tauri/src/updates.rs). That URL only works when
the release `latest` points to carries `beta.json` and `stable.json` as assets.

Usage, after the feed is verified (`verify_prepared_release.py --feed`) and copied to the
website (docs/releasing.md):
  attach_release_feeds.py --tag v0.8.0-beta --beta build/release-0.8.0-beta/beta.json \\
      --stable <website>/updates/stable.json [--dry-run]
  attach_release_feeds.py --check --beta ... --stable ...

The first form checks both files and uploads them under those exact names (replacing older
copies on that release). `--check` downloads both files from the fallback URL and fails
unless they match the local ones byte for byte, which is also what fails when the release
is a prerelease or not marked latest: `releases/latest` skips those.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path

REPO = "HerRei/local-upscale"
FALLBACK_FEED = f"https://github.com/{REPO}/releases/latest/download"
FEED_NAMES = ("beta.json", "stable.json")
VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.]+)?")


def _feed(path: Path, label: str) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ValueError(f"{label} feed {path} cannot be read: {error}") from error
    if not isinstance(data, dict) or not isinstance(data.get("platforms"), dict):
        raise ValueError(f"{label} feed {path} has no platforms object")
    version = data.get("version")
    if not isinstance(version, str) or not VERSION.fullmatch(version):
        raise ValueError(f"{label} feed {path} has no valid version")
    return data


def check_feeds(tag: str | None, beta: Path, stable: Path) -> None:
    """The beta feed is this release's; the stable feed holds no prerelease."""
    beta_feed = _feed(beta, "beta")
    stable_feed = _feed(stable, "stable")
    if tag is not None:
        if not tag.startswith("v") or beta_feed["version"] != tag[1:]:
            raise ValueError(f"beta feed is for {beta_feed['version']}, not the release {tag}")
    if not beta_feed["platforms"]:
        raise ValueError("beta feed has no platform entries")
    for key, entry in beta_feed["platforms"].items():
        if not isinstance(entry, dict) or not entry.get("signature"):
            raise ValueError(f"beta feed entry {key} is not signed")
    if "-" in stable_feed["version"]:
        raise ValueError("stable feed names a prerelease")
    if stable_feed["version"] != "0.0.0" and not stable_feed["platforms"]:
        raise ValueError("stable feed names a release without platform entries")


def staged_copies(beta: Path, stable: Path, folder: Path) -> list[Path]:
    """Copies named as the app requests them: GitHub names an asset after its file."""
    copies = []
    for source, name in zip((beta, stable), FEED_NAMES, strict=True):
        target = folder / name
        shutil.copyfile(source, target)
        copies.append(target)
    return copies


def upload_command(tag: str, files: list[Path]) -> list[str]:
    return ["gh", "release", "upload", tag, *map(str, files), "--repo", REPO, "--clobber"]


def attach(
    tag: str,
    beta: Path,
    stable: Path,
    *,
    dry_run: bool,
    run: Callable[[list[str]], int] = lambda command: subprocess.run(command).returncode,
) -> int:
    check_feeds(tag, beta, stable)
    with tempfile.TemporaryDirectory(prefix="localsr-feeds-") as folder:
        command = upload_command(tag, staged_copies(beta, stable, Path(folder)))
        print(" ".join(command))
        if dry_run:
            return 0
        return run(command)


def _download(url: str) -> bytes | None:
    request = urllib.request.Request(url, headers={"User-Agent": "localsr-release-check"})
    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        print(f"{url}: HTTP {error.code}", file=sys.stderr)
    except urllib.error.URLError as error:
        print(f"{url}: {error.reason}", file=sys.stderr)
    return None


def check_published(
    beta: Path,
    stable: Path,
    *,
    base: str = FALLBACK_FEED,
    download: Callable[[str], bytes | None] = _download,
) -> int:
    """0 when the fallback host serves exactly these feeds."""
    problems = 0
    for path, name in zip((beta, stable), FEED_NAMES, strict=True):
        url = f"{base}/{name}"
        served = download(url)
        if served is None:
            problems += 1
        elif served != path.read_bytes():
            print(f"{url}: differs from {path}", file=sys.stderr)
            problems += 1
        else:
            print(f"{url}: OK")
    return 1 if problems else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--tag", help="Release tag, for example v0.8.0-beta")
    parser.add_argument("--beta", type=Path, required=True, help="The verified beta.json")
    parser.add_argument(
        "--stable", type=Path, required=True, help="The stable.json the website serves"
    )
    parser.add_argument("--dry-run", action="store_true", help="Only print the upload")
    parser.add_argument(
        "--check", action="store_true", help="Compare the fallback host's feeds instead"
    )
    args = parser.parse_args(argv)
    try:
        if args.check:
            check_feeds(args.tag, args.beta, args.stable)
            return check_published(args.beta, args.stable)
        if not args.tag:
            parser.error("--tag is required to attach the feeds")
        return attach(args.tag, args.beta, args.stable, dry_run=args.dry_run)
    except ValueError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
