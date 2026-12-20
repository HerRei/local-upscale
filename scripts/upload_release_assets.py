#!/usr/bin/env python3
"""Upload release assets with bounded SHA-256-verified retries."""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
import time
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_asset_lookup  # noqa: E402

CHUNK_SIZE = 1024 * 1024
DEFAULT_MAX_ATTEMPTS = 5
DEFAULT_RETRY_DELAY = 30.0


def sha256_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(CHUNK_SIZE):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def missing_assets(repo: str, tag: str, wanted: dict[Path, str]) -> list[Path]:
    published = {
        (str(asset.get("name") or ""), str(asset.get("digest") or ""))
        for asset in release_asset_lookup.release_assets(repo, tag)
        if asset.get("state") == "uploaded"
    }
    return [path for path, digest in wanted.items() if (path.name, digest) not in published]


def upload_assets(
    repo: str,
    tag: str,
    files: list[Path],
    *,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    retry_delay: float = DEFAULT_RETRY_DELAY,
) -> list[Path]:
    if not files:
        raise ValueError("at least one file is required")
    if max_attempts < 1:
        raise ValueError("max_attempts must be at least 1")

    seen_names: set[str] = set()
    wanted: dict[Path, str] = {}
    for path in files:
        if not path.is_file():
            raise ValueError(f"release asset does not exist: {path}")
        if path.name in seen_names:
            raise ValueError(f"duplicate release asset name: {path.name}")
        seen_names.add(path.name)
        wanted[path] = sha256_digest(path)

    def check_missing() -> list[Path]:
        # Retry reads independently of uploads so a failed verification cannot cause a re-upload.
        for attempt in range(1, max_attempts):
            try:
                return missing_assets(repo, tag, wanted)
            except subprocess.CalledProcessError as error:
                print(
                    f"Release asset listing failed (exit {error.returncode}), "
                    f"retrying after attempt {attempt}/{max_attempts}.",
                    file=sys.stderr,
                    flush=True,
                )
                if retry_delay > 0:
                    time.sleep(retry_delay)
        return missing_assets(repo, tag, wanted)

    missing = check_missing()
    if not missing:
        print("The release carries every file with its built SHA-256.", flush=True)
        return []

    for attempt in range(1, max_attempts + 1):
        print(
            f"Attempt {attempt}/{max_attempts}: uploading {' '.join(str(p) for p in missing)}",
            flush=True,
        )
        result = subprocess.run(
            [
                "gh",
                "release",
                "upload",
                tag,
                *(str(path) for path in missing),
                "--repo",
                repo,
                "--clobber",
            ],
            check=False,
        )
        if result.returncode != 0 and retry_delay > 0:
            time.sleep(retry_delay)
        missing = check_missing()
        if not missing:
            print("The release carries every file with its built SHA-256.", flush=True)
            return []
        if result.returncode == 0 and retry_delay > 0:
            time.sleep(retry_delay)
            if attempt == max_attempts:
                missing = check_missing()
                if not missing:
                    print("The release carries every file with its built SHA-256.", flush=True)
                    return []

    return missing


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repo", help="GitHub repository in OWNER/REPO form")
    parser.add_argument("tag", help="Release tag to attach assets to")
    parser.add_argument("files", nargs="+", type=Path, help="Asset files to upload")
    parser.add_argument(
        "--max-attempts",
        type=int,
        default=DEFAULT_MAX_ATTEMPTS,
        help="Maximum upload attempts (default: %(default)s)",
    )
    parser.add_argument(
        "--retry-delay",
        type=float,
        default=DEFAULT_RETRY_DELAY,
        help="Seconds to wait between retries (default: %(default)s)",
    )
    args = parser.parse_args(argv)
    missing = upload_assets(
        args.repo,
        args.tag,
        args.files,
        max_attempts=args.max_attempts,
        retry_delay=args.retry_delay,
    )
    if missing:
        names = ", ".join(path.name for path in missing)
        print(f"Some files never reached {args.tag}: {names}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
