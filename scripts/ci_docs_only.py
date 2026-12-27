#!/usr/bin/env python3
"""Classify whether a pull request changes only standalone documentation files.

Used inside `.github/workflows/ci.yml` so `CI` still runs (`lint` and `dependency-review`
always execute, satisfying `Required checks` and `Dependabot auto-merge`), while skipping
the multi-runner Playwright and PyTorch suites when every changed path is standalone prose
documentation that no test suite asserts against (`docs/design/**`, community Markdown files,
and GitHub issue/PR templates). All other `docs/**/*.md` files are asserted by pytest suites
(such as `tests/test_release_targets.py`, `tests/test_hardware_matrix_docs.py`, and licensing
tests) and therefore run full CI. Fails closed (`docs_only=false`) outside `pull_request`
runs, on empty diffs, or on any git error.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

TOP_LEVEL_PROSE = frozenset(
    {
        "CODE_OF_CONDUCT.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
    }
)


def is_standalone_doc_path(raw_path: str) -> bool:
    path = raw_path.strip().replace("\\", "/").lstrip("/")
    if not path or not path.endswith(".md"):
        return False
    parts = Path(path).parts
    if ".." in parts:
        return False
    if path in TOP_LEVEL_PROSE:
        return True
    if len(parts) >= 3 and parts[0] == "docs" and parts[1] == "design":
        return True
    return path == ".github/PULL_REQUEST_TEMPLATE.md" or (
        len(parts) >= 3 and parts[0] == ".github" and parts[1] == "ISSUE_TEMPLATE"
    )


def is_docs_only(paths: list[str]) -> bool:
    return bool(paths) and all(is_standalone_doc_path(path) for path in paths)


def pull_request_changed_paths(repo: Path) -> list[str] | None:
    """Changed paths between the base parent (`HEAD^1`) and the PR merge commit (`HEAD`)."""
    verify = subprocess.run(
        ["git", "-C", str(repo), "rev-parse", "--verify", "-q", "HEAD^2"],
        capture_output=True,
        text=True,
        check=False,
    )
    if verify.returncode != 0:
        return None
    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", "--no-renames", "HEAD^1", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if diff.returncode != 0:
        return None
    return [line for line in diff.stdout.splitlines() if line.strip()]


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    repo = Path(args[0]) if args else Path.cwd()
    docs_only = False
    if os.environ.get("GITHUB_EVENT_NAME") == "pull_request":
        changed = pull_request_changed_paths(repo)
        if changed is not None:
            docs_only = is_docs_only(changed)
    value = "true" if docs_only else "false"
    output_path = os.environ.get("GITHUB_OUTPUT")
    if output_path:
        with Path(output_path).open("a", encoding="utf-8") as handle:
            handle.write(f"docs_only={value}\n")
    print(f"docs_only={value}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
