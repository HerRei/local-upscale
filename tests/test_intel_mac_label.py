"""The Intel Mac download says "not yet run on an Intel Mac" until its packaged app has run on one.

The owner's call (24 Dec 2026): the Intel Mac DMG is labelled until the `intel-mac-app` job of
`.github/workflows/intel-mac-smoke.yml` (the packaged app on GitHub's Intel Mac runner) is
green on the release commit. The label lives once, as `hardware_note` on the target in
`ci/tauri-targets.json`; the docs that describe the download repeat it. Release day removes
the field, and these tests then name every doc that still carries the words
(docs/releasing.md, "Intel Mac label").
"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_targets  # noqa: E402

NOTE = "not yet run on an Intel Mac"
# Every place in this repository that describes the Intel Mac download.
LABELLED_DOCS = tuple(
    dict.fromkeys(
        (
            "docs/hardware-support.md",
            "docs/download.md",
            "docs/platforms.md",
            "docs/intel-mac.md",
            "docs/releases/v0.8.0-beta.md",
            f"docs/releases/v{release_targets.version()}.md",
        )
    )
)


def _intel_target() -> dict:
    return release_targets.target("macos-x86_64-cpu")


def test_the_intel_mac_target_carries_the_hardware_note() -> None:
    assert _intel_target().get("hardware_note") == NOTE


def test_the_release_notes_table_labels_the_intel_mac_download() -> None:
    note = _intel_target().get("hardware_note")
    table = release_targets.download_table("0.8.0-beta")
    row = next(line for line in table.splitlines() if "macOS-x86_64-Labs.dmg" in line)
    if note:
        assert (
            row
            == f"| Mac, Intel (legacy, Labs) | `LocalSR-v0.8.0-beta-macOS-x86_64-Labs.dmg` ({note}) |"
        )
    else:
        assert NOTE not in table
    # No other download carries it.
    assert sum(NOTE in line for line in table.splitlines()) == (1 if note else 0)


@pytest.mark.parametrize("relative", LABELLED_DOCS)
def test_each_doc_says_the_note_exactly_while_the_registry_does(relative: str) -> None:
    text = (ROOT / relative).read_text(encoding="utf-8")
    if _intel_target().get("hardware_note"):
        assert NOTE in text, f"{relative} describes the Intel Mac download without the label"
    else:
        assert NOTE not in text, f"{relative} still says {NOTE!r}; remove it (release day)"


def test_the_release_checklist_says_when_and_how_the_note_goes() -> None:
    releasing = (ROOT / "docs/releasing.md").read_text(encoding="utf-8")
    section = releasing.split("### Intel Mac label", 1)[1].split("\n### ", 1)[0]
    assert "intel-mac-app" in section
    assert "intel-mac-smoke.yml" in section
    assert "release commit" in section
    assert "`hardware_note`" in section
    assert "tests/test_intel_mac_label.py" in section


def _registry_with(note: object, *, target_id: str = "macos-x86_64-cpu") -> dict:
    registry = json.loads(release_targets.REGISTRY.read_text(encoding="utf-8"))
    registry = copy.deepcopy(registry)
    for entry in registry["targets"]:
        entry.pop("hardware_note", None)
        if entry["id"] == target_id:
            entry["hardware_note"] = note
    return registry


@pytest.mark.parametrize(
    ("note", "target_id"),
    [
        ("", "macos-x86_64-cpu"),
        (7, "macos-x86_64-cpu"),
        # A Tier A download is never shipped unrun.
        (NOTE, "macos-arm64-mps"),
    ],
)
def test_the_registry_refuses_a_bad_hardware_note(
    tmp_path: Path, monkeypatch, note: object, target_id: str
) -> None:
    path = tmp_path / "tauri-targets.json"
    path.write_text(json.dumps(_registry_with(note, target_id=target_id)), encoding="utf-8")
    monkeypatch.setattr(release_targets, "REGISTRY", path)
    with pytest.raises(ValueError, match="hardware_note"):
        release_targets.targets()
