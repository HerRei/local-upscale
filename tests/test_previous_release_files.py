"""Previous-release file lists for the shipped-binaries gate's review_on_new check."""

from __future__ import annotations

import io
import json
import sys
import urllib.error
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import previous_release_files  # noqa: E402
import verify_shipped_binaries as gate  # noqa: E402

ELF_MAGIC = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56


def _http_error(url: str, code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(url, code, "error", {}, io.BytesIO())


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _cuda_tree(root: Path) -> Path:
    engine = root / "usr/lib/LocalSR/engine"
    _write(root / "usr/bin/localsr-next", ELF_MAGIC)
    _write(engine / "localsr-worker", ELF_MAGIC)
    _write(engine / "_internal/nvidia/cudnn/lib/libcudnn.so.9", ELF_MAGIC)
    # A review_on_new cuDNN file that is new against the fake list and not in reviewed_new_files
    # (libcudnn_ext.so.9 was reviewed in lane 445, so it no longer serves here).
    _write(engine / "_internal/nvidia/cudnn/lib/libcudnn_ops.so.9", ELF_MAGIC)
    return root


def test_previous_list_names_the_engine_target_asset_of_the_newest_older_release(
    tmp_path: Path, monkeypatch
) -> None:
    fetched: list[str] = []

    def fake_fetch(url: str, dest: Path) -> Path:
        fetched.append(url)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(json.dumps({"files": [{"path": "localsr-worker"}]}), encoding="utf-8")
        return dest

    monkeypatch.setattr(previous_release_files, "_fetch_file", fake_fetch)
    out = tmp_path / "previous.json"
    # The .deb has no engine of its own; it reads the CPU AppImage engine's list.
    assert (
        previous_release_files.main(["--target", "linux-x86_64-cpu-deb", "--output", str(out)]) == 0
    )
    tag = previous_release_files.OLDER_RELEASES[-1]
    assert fetched == [
        f"https://github.com/HerRei/local-upscale/releases/download/{tag}/"
        f"LocalSR-{tag}-Linux-CPU-x86_64.engine-files.json"
    ]
    assert gate.load_previous_files(out) == {"engine/localsr-worker"}


def test_previous_list_is_empty_for_an_edition_the_release_did_not_publish(
    tmp_path: Path, monkeypatch
) -> None:
    def missing(url: str, dest: Path) -> Path:
        raise _http_error(url, 404)

    monkeypatch.setattr(previous_release_files, "_fetch_file", missing)
    out = tmp_path / "previous.json"
    assert previous_release_files.write_previous_files("macos-x86_64-cpu", out) == 0
    assert gate.load_previous_files(out) == set()


def test_a_new_edition_with_a_review_baseline_diffs_against_that_editions_list(
    tmp_path: Path, monkeypatch
) -> None:
    """The CUDA 12 (Legacy) edition is new in 0.8.0: the files it shares with the main CUDA
    edition (cuDNN, NCCL, NVSHMEM's host library, cuda-bindings) were reviewed when that edition
    shipped them, so only the files the main edition never shipped count as new."""
    tag = previous_release_files.OLDER_RELEASES[-1]
    fetched: list[str] = []

    def fake_fetch(url: str, dest: Path) -> Path:
        fetched.append(url)
        if "CUDA12-Legacy" in url:
            raise _http_error(url, 404)
        dest.parent.mkdir(parents=True, exist_ok=True)
        files = [{"path": "localsr-worker"}, {"path": "_internal/nvidia/cudnn/lib/libcudnn.so.9"}]
        dest.write_text(json.dumps({"files": files}), encoding="utf-8")
        return dest

    monkeypatch.setattr(previous_release_files, "_fetch_file", fake_fetch)
    out = tmp_path / "previous.json"
    assert previous_release_files.write_previous_files("linux-x86_64-cuda12-legacy", out) == 2
    base = f"https://github.com/HerRei/local-upscale/releases/download/{tag}/LocalSR-{tag}"
    assert fetched == [
        f"{base}-Linux-CUDA12-Legacy-x86_64.engine-files.json",
        f"{base}-Linux-CUDA-x86_64.engine-files.json",
    ]
    assert gate.load_previous_files(out) == {
        "engine/localsr-worker",
        "engine/_internal/nvidia/cudnn/lib/libcudnn.so.9",
    }


def test_previous_list_download_errors_fail_instead_of_skipping(
    tmp_path: Path, monkeypatch
) -> None:
    def broken(url: str, dest: Path) -> Path:
        raise _http_error(url, 503)

    monkeypatch.setattr(previous_release_files, "_fetch_file", broken)
    out = tmp_path / "previous.json"
    with pytest.raises(urllib.error.HTTPError):
        previous_release_files.write_previous_files("linux-x86_64-cuda", out)
    assert not out.exists()


def test_linux_release_gate_flags_new_review_on_new_files_from_the_previous_list(
    tmp_path: Path, monkeypatch
) -> None:
    def fake_fetch(url: str, dest: Path) -> Path:
        dest.parent.mkdir(parents=True, exist_ok=True)
        files = [{"path": "localsr-worker"}, {"path": "_internal/nvidia/cudnn/lib/libcudnn.so.9"}]
        dest.write_text(json.dumps({"files": files}), encoding="utf-8")
        return dest

    monkeypatch.setattr(previous_release_files, "_fetch_file", fake_fetch)
    previous = tmp_path / "previous.json"
    previous_release_files.write_previous_files("linux-x86_64-cuda", previous)
    tree = _cuda_tree(tmp_path / "appdir")
    report = tmp_path / "report.json"
    args = [str(tree), "--platform", "linux", "--previous-files", str(previous)]
    assert gate.main([*args, "--output", str(report)]) == 1
    result = json.loads(report.read_text(encoding="utf-8"))
    assert [item["file"] for item in result["new_review_required"]] == [
        "engine/_internal/nvidia/cudnn/lib/libcudnn_ops.so.9"
    ]
    assert gate.main([*args, "--preview", "--output", str(report)]) == 0


def _gate_steps(workflow: str) -> list[tuple[str, str]]:
    import yaml

    doc = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text(encoding="utf-8"))
    return [
        (job_name, str(step.get("run", "")))
        for job_name, job in doc["jobs"].items()
        for step in job.get("steps", [])
        if "verify_shipped_binaries.py" in str(step.get("run", ""))
    ]


def test_every_release_gate_diffs_against_the_previous_release() -> None:
    """review_on_new only works with --previous-files: every package that is released runs
    the gate with a previous-release list (regression review M11)."""
    windows = _gate_steps("windows-installers.yml")
    assert {job for job, _ in windows} == {"installer", "installer-arm64", "installer-labs"}
    for job, run in windows:
        assert "'--previous-files', 'packaging/windows/previous-engine-files.txt'" in run, job

    linux = _gate_steps("linux-appimages.yml")
    assert {job for job, _ in linux} == {"appimage", "appimage-labs"}
    for job, run in linux:
        for line in run.splitlines():
            if "_BINARIES_ARGS=(" in line:
                assert "--previous-files /mnt/lsr/previous-" in line, (job, line)
        assert "scripts/previous_release_files.py --target" in run, job

    for script, target in (
        ("release_macos_beta.sh", "macos-arm64-mps"),
        ("release_macos_intel.sh", "macos-x86_64-cpu"),
    ):
        text = (SCRIPTS / script).read_text(encoding="utf-8")
        assert f"previous_release_files.py --target {target}" in text, script
        for line in text.splitlines():
            if "verify_shipped_binaries.py" in line:
                assert "--previous-files" in line, (script, line)
