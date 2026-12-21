"""Guard that docs/dev/hardware-test-matrix.md and docs/hardware-support.md stay in sync with source."""

from __future__ import annotations

import ast
import importlib.util
import json
import re
from pathlib import Path

from localsr.core import hw_video, presets

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
USER_DOC = ROOT / "docs" / "hardware-support.md"
DEV_MATRIX_DOC = ROOT / "docs" / "dev" / "hardware-test-matrix.md"
TARGETS_FILE = ROOT / "ci" / "tauri-targets.json"
LOCKS_DIR = ROOT / "requirements" / "locks"
BACKEND_VALIDATION_FILE = ROOT / "src" / "localsr" / "core" / "backend_validation.py"


def _load_release_targets():
    spec = importlib.util.spec_from_file_location(
        "_hardware_matrix_release_targets", SCRIPTS / "release_targets.py"
    )
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


release_targets = _load_release_targets()

# Matches backticked or plain repo-relative file:line citations (e.g. `src/localsr/core/hardware.py:551`).
_FILE_LINE_RE = re.compile(
    r"`((?:src|desktop|scripts|packaging|ci|requirements|tests|docs|\.github)/[A-Za-z0-9_./-]+\.[A-Za-z0-9]+):(\d+)(?:-\d+)?`"
)


def _probe_backends_from_source() -> set[str]:
    """Extract backend literals handled by localsr.core.backend_validation.probe()."""
    tree = ast.parse(BACKEND_VALIDATION_FILE.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "probe":
            for child in ast.walk(node):
                if (
                    isinstance(child, ast.Compare)
                    and isinstance(child.left, ast.Name)
                    and child.left.id == "normalized"
                    and len(child.ops) == 1
                    and isinstance(child.ops[0], ast.Eq)
                    and len(child.comparators) == 1
                    and isinstance(child.comparators[0], ast.Constant)
                    and isinstance(child.comparators[0].value, str)
                ):
                    found.add(child.comparators[0].value)
            break
    assert found, "could not extract backend literals from backend_validation.probe()"
    return found


def _matrix_rows(text: str) -> list[str]:
    """Return non-header, non-separator Markdown table rows."""
    rows: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        if re.fullmatch(r"\|[\s:|-]+\|", stripped):
            continue
        rows.append(stripped)
    return rows


def test_hardware_docs_exist() -> None:
    assert USER_DOC.is_file(), f"missing {USER_DOC.relative_to(ROOT)}"
    assert DEV_MATRIX_DOC.is_file(), f"missing {DEV_MATRIX_DOC.relative_to(ROOT)}"


def test_dev_matrix_covers_every_release_target_and_tier() -> None:
    text = DEV_MATRIX_DOC.read_text(encoding="utf-8")
    rows = _matrix_rows(text)
    registry = json.loads(TARGETS_FILE.read_text(encoding="utf-8"))

    for tier in sorted(release_targets.TIERS):
        assert f"Tier {tier}" in text, f"Release tier {tier!r} missing from dev matrix"

    for entry in registry["targets"]:
        target_id = entry["id"]
        tier = release_targets.target_tier(entry)
        backend = entry["backend"]
        matching_rows = [row for row in rows if target_id in row]
        assert matching_rows, (
            f"Release target {target_id!r} (tier {tier}, backend {backend}) "
            f"is missing from {DEV_MATRIX_DOC.relative_to(ROOT)}"
        )
        assert any(f"Tier {tier}" in row or f"| {tier} |" in row for row in matching_rows), (
            f"Release target {target_id!r} row does not record Tier {tier}"
        )

    for entry in registry.get("withheld_targets", []):
        target_id = entry["id"]
        matching_rows = [row for row in rows if target_id in row]
        assert matching_rows, (
            f"Withheld target {target_id!r} is missing from {DEV_MATRIX_DOC.relative_to(ROOT)}"
        )
        assert any("withheld" in row.lower() for row in matching_rows), (
            f"Withheld target {target_id!r} row must mark it as withheld"
        )


def test_dev_matrix_covers_every_lockfile_and_runtime_backend() -> None:
    text = DEV_MATRIX_DOC.read_text(encoding="utf-8")
    lower = text.lower()

    for lockfile in sorted(LOCKS_DIR.glob("*.txt")):
        lock_id = lockfile.stem
        assert lock_id in text, (
            f"Backend lockfile {lockfile.relative_to(ROOT)} ({lock_id}) "
            f"is missing from {DEV_MATRIX_DOC.relative_to(ROOT)}"
        )

    for backend in sorted(_probe_backends_from_source()):
        assert backend in lower, (
            f"backend_validation.probe() backend {backend!r} missing from dev matrix"
        )

    for extra_backend in ("openvino", "core ml", "mlx"):
        assert extra_backend in lower, f"Runtime backend {extra_backend!r} missing from dev matrix"

    for hw_tier in presets.HardwareTier:
        assert hw_tier.value in text, (
            f"presets.HardwareTier.{hw_tier.name} ({hw_tier.value!r}) missing from dev matrix"
        )

    for encoder in sorted(hw_video._BACKEND_ENCODERS.values()):
        assert encoder in text, f"Hardware AV1 encoder {encoder!r} missing from dev matrix"

    for video_engine in ("VideoToolbox", "Media Foundation", "D3D11VA", "VA-API"):
        assert video_engine in text, f"Video engine {video_engine!r} missing from dev matrix"


def test_dev_matrix_file_line_citations_exist_and_are_in_range() -> None:
    text = DEV_MATRIX_DOC.read_text(encoding="utf-8")
    matches = _FILE_LINE_RE.findall(text)
    assert len(matches) >= 20, "expected file:line source citations throughout the dev matrix"

    line_counts: dict[str, int] = {}
    for rel_path, raw_line in matches:
        target = ROOT / rel_path
        assert target.is_file(), f"cited file does not exist: {rel_path}:{raw_line}"
        if rel_path not in line_counts:
            line_counts[rel_path] = len(target.read_text(encoding="utf-8").splitlines())
        line_no = int(raw_line)
        assert 1 <= line_no <= line_counts[rel_path], (
            f"cited line out of range: {rel_path}:{line_no} (file has {line_counts[rel_path]} lines)"
        )


def test_user_hardware_support_doc_covers_os_tiers_and_workarounds() -> None:
    text = USER_DOC.read_text(encoding="utf-8")
    for required in (
        "macOS",
        "Intel",
        "Windows",
        "Windows on ARM",
        "Linux",
        "Tier A",
        "Tier B",
        "HSA_OVERRIDE_GFX_VERSION",
        "580",
        "RDNA 2",
        "XPU",
        "Quick Sync",
        "VideoToolbox",
        "Media Foundation",
    ):
        assert required in text, f"{required!r} missing from {USER_DOC.relative_to(ROOT)}"
