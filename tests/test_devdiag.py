"""Tests for the Python engine devdiag module and PyInstaller spec exclusion."""

from __future__ import annotations

import ast
import json
from pathlib import Path

from localsr import devdiag

ROOT = Path(__file__).resolve().parents[1]


def test_devdiag_is_inactive_without_env(monkeypatch, tmp_path):
    monkeypatch.delenv("LOCALSR_DEVDIAG", raising=False)
    monkeypatch.setenv("LOCALSR_DEVDIAG_DIR", str(tmp_path))
    assert devdiag.is_enabled() is False
    assert devdiag.init_sink(tmp_path) is None
    assert devdiag.record("startup", "engine", {"count": 1}) is False
    assert list(tmp_path.iterdir()) == []


def test_devdiag_buffer_is_bounded_ordered_and_writes_jsonl(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_DEVDIAG", "1")
    buffer = devdiag.DevDiagBuffer(capacity=3)
    buffer.record("startup", "ev-0", {"seq": 0, "ok": True})
    sink_path = buffer.set_sink_dir(tmp_path)
    try:
        for idx in range(1, 5):
            buffer.record("job", f"ev-{idx}", {"seq": idx, "ratio": 0.5 * idx, "bad": object()})
    finally:
        buffer.close_sink()

    snap = buffer.snapshot()
    assert snap["marker"] == devdiag.DEVDIAG_MARKER
    assert snap["layer"] == "engine"
    assert snap["enabled"] is True
    assert snap["capacity"] == 3
    assert snap["recorded"] == 5
    assert snap["dropped"] == 2
    assert [e["id"] for e in snap["events"]] == ["ev-2", "ev-3", "ev-4"]
    assert [e["fields"]["seq"] for e in snap["events"]] == [2, 3, 4]
    assert all("bad" not in e["fields"] for e in snap["events"])

    lines = [json.loads(line) for line in sink_path.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 5
    assert [line["id"] for line in lines] == ["ev-0", "ev-1", "ev-2", "ev-3", "ev-4"]
    assert all(
        set(line.keys()) == {"t_ms", "layer", "kind", "id", "fields"} and line["layer"] == "engine"
        for line in lines
    )


def test_devdiag_module_functions_work_when_env_is_set(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALSR_DEVDIAG", "1")
    monkeypatch.setenv("LOCALSR_DEVDIAG_DIR", str(tmp_path))
    monkeypatch.setattr(devdiag, "_BUFFER", devdiag.DevDiagBuffer(capacity=8))
    sink_path = devdiag.init_sink()
    try:
        assert sink_path is not None
        assert sink_path.parent == tmp_path
        assert devdiag.record("probe", "p-1", {"width": 1920, "nan": float("nan")}) is True
        snap = devdiag.snapshot()
        assert snap["recorded"] == 1
        assert snap["events"][0]["fields"] == {"width": 1920, "nan": "nan"}
    finally:
        devdiag.close_sink()


def test_tauri_worker_spec_excludes_localsr_devdiag():
    spec_source = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    tree = ast.parse(spec_source)
    excluded: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.keyword) and node.arg == "excludes":
            if isinstance(node.value, ast.List):
                excluded.extend(
                    elt.value
                    for elt in node.value.elts
                    if isinstance(elt, ast.Constant) and isinstance(elt.value, str)
                )
    assert "localsr.devdiag" in excluded
