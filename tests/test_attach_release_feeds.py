"""Bug hunt F1: the GitHub fallback feed needs beta.json and stable.json on the release."""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import attach_release_feeds as feeds  # noqa: E402

PLACEHOLDER = {"version": "0.0.0", "notes": "No stable release yet.", "platforms": {}}


def write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data, indent=2) + "\n")
    return path


def beta_feed(version: str = "0.8.0-beta") -> dict:
    return {
        "version": version,
        "notes": "",
        "platforms": {"darwin-aarch64-mps-native": {"url": "https://x/a", "signature": "c2ln"}},
    }


def test_the_fallback_is_the_url_the_app_reads():
    source = (ROOT / "desktop/src-tauri/src/updates.rs").read_text()
    match = re.search(r'DEFAULT_FALLBACK_FEED: &str =\s*"([^"]+)"', source)
    assert match and match.group(1) == feeds.FALLBACK_FEED
    # The app asks for `<base>/<channel>.json` for both channels.
    assert '"stable" | "beta"' in source and 'format!("{base}/{channel}.json")' in source


def test_attaches_both_feeds_under_the_names_the_app_requests(tmp_path):
    beta = write(tmp_path / "beta-verified.json", beta_feed())
    stable = write(tmp_path / "site-stable.json", PLACEHOLDER)
    commands = []

    def run(command):
        commands.append(command)
        uploaded = [Path(arg) for arg in command[4:6]]
        assert [path.name for path in uploaded] == ["beta.json", "stable.json"]
        assert uploaded[0].read_bytes() == beta.read_bytes()
        assert uploaded[1].read_bytes() == stable.read_bytes()
        return 0

    assert feeds.attach("v0.8.0-beta", beta, stable, dry_run=False, run=run) == 0
    assert len(commands) == 1
    command = commands[0]
    assert command[:4] == ["gh", "release", "upload", "v0.8.0-beta"]
    assert command[-3:] == ["--repo", "HerRei/local-upscale", "--clobber"]

    commands.clear()
    assert feeds.attach("v0.8.0-beta", beta, stable, dry_run=True, run=run) == 0
    assert commands == []


@pytest.mark.parametrize(
    ("beta", "stable", "message"),
    [
        (beta_feed("0.7.4-beta"), PLACEHOLDER, "not the release"),
        ({**beta_feed(), "platforms": {}}, PLACEHOLDER, "no platform entries"),
        (
            {**beta_feed(), "platforms": {"darwin-aarch64-mps-native": {"url": "https://x"}}},
            PLACEHOLDER,
            "not signed",
        ),
        (beta_feed(), {**PLACEHOLDER, "version": "0.8.0-beta"}, "prerelease"),
        (beta_feed(), {"version": "0.0.0"}, "no platforms"),
    ],
)
def test_refuses_a_feed_that_does_not_belong_to_the_release(tmp_path, beta, stable, message):
    beta_path = write(tmp_path / "beta.json", beta)
    stable_path = write(tmp_path / "stable.json", stable)
    with pytest.raises(ValueError, match=message):
        feeds.attach("v0.8.0-beta", beta_path, stable_path, dry_run=True, run=lambda _: 0)


def test_check_fails_on_a_missing_or_different_feed(tmp_path):
    beta = write(tmp_path / "beta.json", beta_feed())
    stable = write(tmp_path / "stable.json", PLACEHOLDER)
    served = {
        f"{feeds.FALLBACK_FEED}/beta.json": beta.read_bytes(),
        f"{feeds.FALLBACK_FEED}/stable.json": stable.read_bytes(),
    }
    assert feeds.check_published(beta, stable, download=served.get) == 0
    # What the bug hunt saw: the latest release has no beta.json (404).
    missing = {**served, f"{feeds.FALLBACK_FEED}/beta.json": None}
    assert feeds.check_published(beta, stable, download=missing.get) == 1
    # `latest` still points to an older release.
    older = {**served, f"{feeds.FALLBACK_FEED}/beta.json": b'{"version": "0.7.4-beta"}'}
    assert feeds.check_published(beta, stable, download=older.get) == 1


def test_releasing_docs_attach_and_check_the_feeds():
    docs = (ROOT / "docs/releasing.md").read_text()
    assert "scripts/attach_release_feeds.py --tag v<version>" in docs
    assert "scripts/attach_release_feeds.py --check" in docs
