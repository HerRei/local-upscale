"""Tests for conservative PR documentation-only classification in CI."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ci_docs_only", ROOT / "scripts" / "ci_docs_only.py")
assert SPEC and SPEC.loader
ci_docs_only = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ci_docs_only)


def test_standalone_prose_docs_classify_as_docs_only() -> None:
    assert ci_docs_only.is_docs_only(
        [
            "docs/design/clipboard-paste.md",
            "docs/design/notes/overview.md",
            "CODE_OF_CONDUCT.md",
            "CONTRIBUTING.md",
            "SECURITY.md",
            ".github/PULL_REQUEST_TEMPLATE.md",
            ".github/ISSUE_TEMPLATE/bug.md",
        ]
    )


@pytest.mark.parametrize(
    "path",
    [
        "",
        "src/localsr/worker/server.py",
        "desktop/src/App.svelte",
        ".github/workflows/ci.yml",
        "docs/beta-readiness.json",
        "README.md",
        "CHANGELOG.md",
        "KNOWN_LIMITATIONS.md",
        "THIRD_PARTY_NOTICES.md",
        "RUST_CRATES_NOTICES.md",
        "docs/testing.md",
        "docs/architecture.md",
        "docs/releasing.md",
        "docs/releases/v0.8.1-beta.md",
        "docs/dev/hardware-test-matrix.md",
        "docs/nvidia-acceleration.md",
        "docs/licensing-nvidia.md",
        "docs/licensing-media.md",
        "docs/model-licenses.md",
        "docs/hardware-support.md",
        "docs/download.md",
        "docs/platforms.md",
        "docs/intel-mac.md",
        "docs/design/../testing.md",
        "docs/design/diagram.png",
    ],
)
def test_code_configs_and_pytest_checked_markdown_run_full_ci(path: str) -> None:
    paths = ["docs/design/notes.md", path] if path else []
    assert not ci_docs_only.is_docs_only(paths)


def test_no_pytest_checked_repo_doc_is_accepted_as_standalone() -> None:
    checked_docs = [
        ROOT / "CHANGELOG.md",
        ROOT / "README.md",
        ROOT / "KNOWN_LIMITATIONS.md",
        *sorted(
            path
            for path in (ROOT / "docs").rglob("*.md")
            if "design" not in path.relative_to(ROOT / "docs").parts
        ),
    ]
    assert checked_docs
    for path in checked_docs:
        rel = path.relative_to(ROOT).as_posix()
        assert not ci_docs_only.is_standalone_doc_path(rel), rel


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )


def test_main_evaluates_pr_merge_commit_and_fails_closed_off_pr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "docs" / "design").mkdir(parents=True)
    (repo / "docs" / "design" / "rfc.md").write_text("base\n", encoding="utf-8")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "base")

    # Non-merge commit always fails closed even on pull_request.
    out_file = tmp_path / "out1.txt"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_file))
    assert ci_docs_only.main([str(repo)]) == 0
    assert out_file.read_text(encoding="utf-8") == "docs_only=false\n"

    # Design-docs-only PR branch merged into main (--no-ff simulates refs/pull/<N>/merge).
    _git(repo, "checkout", "-b", "pr-docs")
    (repo / "docs" / "design" / "rfc.md").write_text("updated\n", encoding="utf-8")
    _git(repo, "commit", "-am", "docs edit")
    _git(repo, "checkout", "main")
    _git(repo, "merge", "--no-ff", "-m", "Merge PR", "pr-docs")

    out_pr = tmp_path / "out2.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_pr))
    assert ci_docs_only.main([str(repo)]) == 0
    assert out_pr.read_text(encoding="utf-8") == "docs_only=true\n"

    # Push / workflow_dispatch on the exact same merge commit still runs full CI.
    out_push = tmp_path / "out3.txt"
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    monkeypatch.setenv("GITHUB_OUTPUT", str(out_push))
    assert ci_docs_only.main([str(repo)]) == 0
    assert out_push.read_text(encoding="utf-8") == "docs_only=false\n"
