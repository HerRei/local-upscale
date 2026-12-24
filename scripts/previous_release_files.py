#!/usr/bin/env python3
"""Write the previous release's engine file list for one release target.

verify_shipped_binaries.py --previous-files diffs a build against it, so native files
that are new since that release and match a `review_on_new` entry in
packaging/third-party/binaries.json need a review before a release (Windows x64 uses the
committed packaging/windows/previous-engine-files.txt instead).

The list is the target's signed `*.engine-files.json` from the newest release in
upgrade_check.OLDER_RELEASES (a .deb reads its engine target's list). A target that release
did not publish (HTTP 404, such as a new edition) gets its `review_baseline` target's list when
it names one (an edition that ships many of that edition's files, reviewed when it shipped them),
and otherwise an empty list: every native file then counts as new. Any other download error
fails, so the check never skips quietly.

    python scripts/previous_release_files.py --target linux-x86_64-cuda --output previous.json
"""

from __future__ import annotations

import argparse
import json
import sys
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from release_targets import target, update_files  # noqa: E402
from upgrade_check import OLDER_RELEASES, RELEASE_HOST, _fetch_file  # noqa: E402


def write_previous_files(target_id: str, output: Path, tag: str = OLDER_RELEASES[-1]) -> int:
    """Write `tag`'s engine file list for `target_id` to `output`; return its file count."""
    requested = target(target_id)
    entry = requested
    if entry.get("engine_target"):
        entry = target(entry["engine_target"])
    release_version = tag.removeprefix("v")
    name = update_files(entry, release_version)["engine_files"]
    url = f"{RELEASE_HOST.format(version=release_version)}/{name}"
    try:
        _fetch_file(url, output)
    except urllib.error.HTTPError as error:
        if error.code != 404:
            raise
        baseline = requested.get("review_baseline")
        if baseline:
            print(
                f"note: {tag} published no {name}; {target_id} diffs against {baseline}'s list",
                file=sys.stderr,
            )
            return write_previous_files(baseline, output, tag)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(json.dumps({"files": []}) + "\n", encoding="utf-8")
        print(
            f"note: {tag} published no {name}; every native file of {target_id} counts as new",
            file=sys.stderr,
        )
        return 0
    files = json.loads(output.read_text(encoding="utf-8")).get("files")
    if not isinstance(files, list) or not files:
        raise SystemExit(f"{url} has no file list")
    print(f"previous release files: {name} ({len(files)} files)", file=sys.stderr)
    return len(files)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", required=True, help="release target id (ci/tauri-targets.json)")
    parser.add_argument("--output", required=True, type=Path, help="where to write the list")
    parser.add_argument("--tag", default=OLDER_RELEASES[-1], help="previous release tag")
    args = parser.parse_args(argv)
    write_previous_files(args.target, args.output, args.tag)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
