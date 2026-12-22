"""Intel Mac (macOS x86_64) legacy release script, smoke, feed merge, and CI smoke tests."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_tauri_preview  # noqa: E402
import required_checks  # noqa: E402


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_build_tauri_preview_omits_edit_runtime_and_adhoc_seal_on_intel_mac(
    monkeypatch, tmp_path: Path
) -> None:
    assert build_tauri_preview.supports_edit_runtime("darwin", "x86_64") is False
    assert build_tauri_preview.supports_edit_runtime("darwin", "arm64") is True
    assert build_tauri_preview.supports_edit_runtime("win32", "arm64") is False

    engine_dir = tmp_path / "engine"
    engine_dir.mkdir()
    config_path = tmp_path / "tauri-worker.conf.json"
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine_dir)
    monkeypatch.setattr(build_tauri_preview, "CONFIG_PATH", config_path)
    monkeypatch.setattr(build_tauri_preview.sys, "platform", "darwin")
    monkeypatch.setattr(build_tauri_preview, "windows_host", lambda: False)
    monkeypatch.setattr(importlib.metadata, "version", lambda name: "2.2.2")
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    monkeypatch.delenv("APPLE_CERTIFICATE", raising=False)

    build_tauri_preview.write_bundle_overlay(target="x86_64-apple-darwin")
    overlay = json.loads(config_path.read_text(encoding="utf-8"))["bundle"]
    macos = overlay.get("macOS", {})
    assert macos.get("minimumSystemVersion") == "14.0"
    assert "signingIdentity" not in macos


def test_smoke_worker_accepts_mps_without_neural_engine_only_when_opted_in(
    monkeypatch, tmp_path: Path
) -> None:
    smoke = _load_module("smoke_worker", ROOT / "packaging" / "smoke_worker.py")
    worker = tmp_path / "localsr-worker"
    worker.write_bytes(b"#!/bin/sh\n")
    worker.chmod(0o755)

    def fake_run(cmd, **_kwargs):
        if "--import-check" in cmd:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"checked": 1, "failed": {}}) + "\n",
                stderr="",
            )
        lines = [
            {"type": "worker_ready", "data": {}},
            {"type": "engine_info", "data": {"features": ["diagnosis"]}},
            {
                "type": "capabilities_info",
                "data": {"devices": [{"id": "mps", "neural_engine": False}]},
            },
        ]
        return SimpleNamespace(
            returncode=0,
            stdout="\n".join(json.dumps(item) for item in lines) + "\n",
            stderr="",
        )

    monkeypatch.setattr(smoke.subprocess, "run", fake_run)

    monkeypatch.setattr(sys, "argv", ["smoke_worker.py", str(worker)])
    assert smoke.main() == 1

    monkeypatch.setattr(
        sys, "argv", ["smoke_worker.py", "--allow-mps-without-neural-engine", str(worker)]
    )
    assert smoke.main() == 0


def test_beta_update_signing_merges_intel_entry_without_overwriting_arm64(
    tmp_path: Path,
) -> None:
    signing = _load_module("beta_update_signing", SCRIPTS / "beta_update_signing.py")
    feed_path = tmp_path / "beta.json"
    arm_entry = {
        "url": "https://example.invalid/arm64.app.tar.gz",
        "signature": "arm-sig",
        "localsr": {
            "backend": "mps",
            "kind": "native",
            "engine": {"manifest": {"sha256": "a" * 64}},
        },
    }
    intel_entry = {
        "url": "https://example.invalid/x86_64.app.tar.gz",
        "signature": "intel-sig",
        "localsr": {
            "backend": "cpu",
            "kind": "native",
            "engine": {"manifest": {"sha256": "b" * 64}},
        },
    }

    # Refuses to overwrite or fabricate a missing release feed.
    entry_path = tmp_path / "intel-entry.json"
    entry_path.write_text(
        json.dumps(
            {
                "version": "0.8.0-beta",
                "target": "darwin-x86_64-cpu-native",
                "entry": intel_entry,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="missing"):
        signing.merge_platform_entry(feed_path, entry_path)

    feed_path.write_text(
        json.dumps(
            {
                "version": "0.8.0-beta",
                "pub_date": "2026-12-21T00:00:00Z",
                "notes": "notes",
                "platforms": {"darwin-aarch64-mps-native": arm_entry},
            }
        ),
        encoding="utf-8",
    )

    merged_key = signing.merge_platform_entry(feed_path, entry_path)
    assert merged_key == "darwin-x86_64-cpu-native"
    result = json.loads(feed_path.read_text(encoding="utf-8"))
    assert result["platforms"]["darwin-aarch64-mps-native"] == arm_entry
    assert result["platforms"]["darwin-x86_64-cpu-native"] == intel_entry

    # Refuses version mismatch.
    wrong_version = tmp_path / "wrong-entry.json"
    wrong_version.write_text(
        json.dumps(
            {
                "version": "0.7.4-beta",
                "target": "darwin-x86_64-cpu-native",
                "entry": intel_entry,
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="version"):
        signing.merge_platform_entry(feed_path, wrong_version)


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="executes scripts/release_macos_intel.sh, a macOS-only script, as a program; "
    "Windows has no exec bit and no POSIX shell to run it",
)
def test_release_macos_intel_script_dry_run_prints_every_step(tmp_path: Path) -> None:
    script = ROOT / "scripts" / "release_macos_intel.sh"
    assert script.is_file()
    assert script.stat().st_mode & stat.S_IXUSR

    feed = tmp_path / "beta.json"
    result = subprocess.run(
        [str(script), "--dry-run", "--feed", str(feed)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "LOCALSR_LEADERBOARD_URL"},
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    out = result.stdout
    for expected in (
        ".venv-x86",
        "arch -x86_64",
        "requirements/locks/macos-x86_64-cpu.txt",
        "--target x86_64-apple-darwin",
        "LOCALSR_OMIT_EDIT_RUNTIME=1",
        "LOCALSR_BUILD_LABS=1",
        "LOCALSR_UPDATE_BACKEND=cpu",
        "LOCALSR_UPDATE_KIND=native",
        "verify_macho_tree.py",
        "--require x86_64",
        "verify_macos_deployment.py",
        "--minimum 14.0",
        "sign_macos_keychain.py",
        "smoke_worker.py",
        "--allow-mps-without-neural-engine",
        "xcrun notarytool submit",
        "xcrun stapler staple",
        "spctl --assess",
        "macOS-x86_64-Labs.dmg",
        "macOS-x86_64.app.tar.gz",
        "darwin-x86_64-cpu-native",
        "prepare_engine_payload.py --target macos-x86_64-cpu",
        "engine-chunks",
        "LibRaw-0.21.4.tar.gz",
        "--platform macos-x86_64",
        "merge-platform",
        "beta_update_signing.py statement",
        "skipping upgrade_check.py",
    ):
        assert expected in out, f"missing {expected!r} in dry-run output"
    assert not feed.exists()


def test_intel_mac_smoke_workflow_is_b_tier_and_never_required() -> None:
    workflow_path = ROOT / ".github" / "workflows" / "intel-mac-smoke.yml"
    assert workflow_path.is_file()
    raw = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)

    triggers = parsed.get(True) or parsed.get("on")
    assert set(triggers) == {"workflow_dispatch"}
    assert parsed.get("permissions") == {"contents": "read"}

    jobs = parsed["jobs"]
    assert "intel-mac-smoke" in jobs
    job = jobs["intel-mac-smoke"]
    assert job["runs-on"] == "macos-15-intel"
    assert job.get("continue-on-error") is True

    script = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "requirements/locks/macos-x86_64-cpu.txt" in script
    assert "--require-hashes" in script
    assert "--no-deps" in script
    assert "AVX2" in script
    assert "localsr process" in script
    assert "localsr_quick_x4_v1" in script
    assert "--device cpu" in script

    required_yml = (ROOT / ".github" / "workflows" / "required.yml").read_text(encoding="utf-8")
    assert "intel-mac-smoke" not in required_yml
    assert parsed["name"] not in required_yml
    assert "intel-mac-smoke.yml" not in required_checks.WATCHED
