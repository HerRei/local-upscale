#!/usr/bin/env python3
"""Decide whether a Dependabot PR may merge itself once "Required checks" passes.

Only the "dev-tools" groups of .github/dependabot.yml qualify, and only when every
updated dependency is on ALLOWLIST, every update is minor or patch, every commit on
the PR is a verified Dependabot commit and only the expected manifest/lock files
changed. Anything unknown fails closed. Run by .github/workflows/dependabot-automerge.yml
(workflow_run on main, no checkout of the PR), which enables or disables GitHub's
auto-merge from the verdict.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from required_checks import GitHub  # noqa: E402

BOT = "dependabot[bot]"
COMMITTERS = {"web-flow", BOT}
# Test and lint tools only; build tools and anything shipped stay manual.
ALLOWLIST = {
    "uv": {"pytest", "pytest-timeout"},
    "npm_and_yarn": {
        "@types/node",
        "jsdom",
        "knip",
        "prettier",
        "prettier-plugin-svelte",
        "svelte-check",
        "typescript",
        "vitest",
    },
}
ALLOWED_PREFIXES = {"npm_and_yarn": ("@testing-library/",)}
FILES = {
    "uv": {"pyproject.toml", "uv.lock"},
    "npm_and_yarn": {"desktop/package.json", "desktop/package-lock.json"},
}
UPDATE_TYPES = {"version-update:semver-minor", "version-update:semver-patch"}


def allowed(ecosystem: str, name: str) -> bool:
    return name in ALLOWLIST.get(ecosystem, set()) or name.startswith(
        ALLOWED_PREFIXES.get(ecosystem, ())
    )


def _unquote_yaml_scalar(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def _parse_updated_dependencies(message: str) -> list[dict[str, str]] | None:
    """Parse Dependabot's `---\\nupdated-dependencies:\\n...` YAML trailer from a commit message."""
    lines = message.splitlines()
    start = None
    for idx in range(len(lines) - 1):
        if lines[idx].strip() == "---" and lines[idx + 1].strip() == "updated-dependencies:":
            start = idx + 2
    if start is None:
        return None
    items: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for raw in lines[start:]:
        stripped = raw.strip()
        if not stripped or stripped == "..." or stripped.startswith("Signed-off-by:"):
            break
        if stripped.startswith("- "):
            if current is not None:
                items.append(current)
            current = {}
            field = stripped[2:].strip()
        else:
            if current is None:
                return None
            field = stripped
        if ":" not in field:
            return None
        key, value = field.split(":", 1)
        current[key.strip()] = _unquote_yaml_scalar(value)
    if current is not None:
        items.append(current)
    return items if items else None


def extract_commit_metadata(head_ref: str, commits: list[dict]) -> tuple[str, str, list[dict]]:
    """Derive `(group, ecosystem, dependencies)` from the PR branch and Dependabot commit trailers.

    Fails closed (returns empty values) if the branch name does not match
    `dependabot/<ecosystem>/...`, any commit lacks a valid trailer, or items disagree on group.
    """
    parts = head_ref.split("/")
    ecosystem = parts[1] if len(parts) >= 3 and parts[0] == "dependabot" else ""
    if not commits:
        return "", ecosystem, []
    groups: set[str] = set()
    dependencies: list[dict] = []
    for commit in commits:
        message = (commit.get("commit") or {}).get("message") or ""
        parsed = _parse_updated_dependencies(message)
        if not parsed:
            return "", ecosystem, []
        for entry in parsed:
            name = entry.get("dependency-name", "")
            update_type = entry.get("update-type", "")
            group = entry.get("dependency-group", "")
            if not name or not group:
                return "", ecosystem, []
            groups.add(group)
            dependencies.append({"dependencyName": name, "updateType": update_type})
    if len(groups) != 1:
        return "", ecosystem, []
    return next(iter(groups)), ecosystem, dependencies


def _write_outputs(eligible: bool, pr_url: str) -> None:
    output = os.environ.get("GITHUB_OUTPUT")
    if output:
        with open(output, "a", encoding="utf-8") as stream:
            stream.write(f"eligible={'true' if eligible else 'false'}\n")
            stream.write(f"pr_url={pr_url}\n")


def _find_open_pr(gh: GitHub, repo: str, sha: str) -> dict | None:
    pulls = gh.paged(f"/repos/{repo}/commits/{sha}/pulls")
    for pull in pulls:
        if (
            pull.get("state") == "open"
            and (pull.get("head") or {}).get("sha") == sha
            and (pull.get("base") or {}).get("ref") == "main"
        ):
            return pull
    return None


def verdict(
    *,
    pull: dict,
    event_sha: str,
    group: str,
    ecosystem: str,
    dependencies: list[dict],
    commits: list[dict],
    files: list[str],
    repo: str,
) -> list[str]:
    """Reasons against auto-merge; empty means eligible."""
    reasons = []
    if pull["user"]["login"] != BOT:
        reasons.append("PR not opened by Dependabot")
    if pull["base"]["ref"] != "main" or pull["head"]["repo"]["full_name"] != repo:
        reasons.append("not a same-repo PR into main")
    if pull["head"]["sha"] != event_sha:
        reasons.append("head moved since this event")
    if group != "dev-tools":
        reasons.append(f"group {group or 'none'} is not dev-tools")
    if ecosystem not in ALLOWLIST:
        reasons.append(f"ecosystem {ecosystem or 'unknown'} has no auto-merge allowlist")
    if not dependencies:
        reasons.append("no dependency metadata")
    for dep in dependencies:
        name = dep.get("dependencyName", "")
        if not allowed(ecosystem, name):
            reasons.append(f"{name or '?'} is not on the allowlist")
        if dep.get("updateType") not in UPDATE_TYPES:
            reasons.append(f"{name or '?'}: {dep.get('updateType') or 'unknown'} update")
    if not commits:
        reasons.append("no commits")
    for commit in commits:
        # GitHub itself commits Dependabot's work ("GitHub <noreply@github.com>"),
        # so the author is what identifies Dependabot, plus GitHub's signature.
        if (commit.get("author") or {}).get("login") != BOT:
            reasons.append(f"commit {commit['sha'][:12]} not authored by Dependabot")
        # GitHub verifies the committer's signature, so the committer must be GitHub
        # itself (web-flow) or Dependabot; anyone else could sign a commit that only
        # claims Dependabot as its author.
        if (commit.get("committer") or {}).get("login") not in COMMITTERS:
            reasons.append(f"commit {commit['sha'][:12]} not committed by GitHub or Dependabot")
        if not commit["commit"].get("verification", {}).get("verified"):
            reasons.append(f"commit {commit['sha'][:12]} not verified")
    if commits and commits[-1]["sha"] != event_sha:
        reasons.append("last commit is not the evaluated head")
    unexpected = sorted(set(files) - FILES.get(ecosystem, set()))
    if unexpected:
        reasons.append("unexpected files: " + ", ".join(unexpected[:5]))
    return reasons


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("number", nargs="?", type=int)
    parser.add_argument("event_sha", nargs="?")
    parser.add_argument("--sha", dest="sha_flag")
    args = parser.parse_args()
    repo = os.environ["GITHUB_REPOSITORY"]
    gh = GitHub(repo, os.environ["GITHUB_TOKEN"])
    if args.sha_flag:
        event_sha = args.sha_flag
        pull = _find_open_pr(gh, repo, event_sha)
        if pull is None:
            print(f"not eligible:\n- no open PR targeting main at {event_sha[:12]}")
            _write_outputs(False, "")
            return 0
        number = int(pull["number"])
    else:
        if args.number is None or not args.event_sha:
            parser.error("pass either --sha SHA or NUMBER EVENT_SHA")
        number = args.number
        event_sha = args.event_sha
        pull, _ = gh.request(f"/repos/{repo}/pulls/{number}")
    commits = gh.paged(f"/repos/{repo}/pulls/{number}/commits")
    files = [f["filename"] for f in gh.paged(f"/repos/{repo}/pulls/{number}/files")]
    env_group = os.environ.get("DEPENDENCY_GROUP", "")
    env_ecosystem = os.environ.get("PACKAGE_ECOSYSTEM", "")
    env_deps_raw = os.environ.get("UPDATED_DEPENDENCIES_JSON", "")
    if env_group or env_ecosystem or env_deps_raw:
        group = env_group
        ecosystem = env_ecosystem
        dependencies = json.loads(env_deps_raw or "[]")
    else:
        head_ref = (pull.get("head") or {}).get("ref") or ""
        group, ecosystem, dependencies = extract_commit_metadata(head_ref, commits)
    reasons = verdict(
        pull=pull,
        event_sha=event_sha,
        group=group,
        ecosystem=ecosystem,
        dependencies=dependencies,
        commits=commits,
        files=files,
        repo=repo,
    )
    eligible = not reasons
    print("eligible" if eligible else "not eligible:\n- " + "\n- ".join(reasons))
    _write_outputs(eligible, str(pull.get("html_url") or ""))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
