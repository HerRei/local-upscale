"""Windows on ARM64 (Snapdragon QNN Labs) target, lockfile, build rules, CI, and release table tests."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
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
if str(ROOT / "packaging" / "ffmpeg") not in sys.path:
    sys.path.insert(0, str(ROOT / "packaging" / "ffmpeg"))

import backend_wheelhouse  # noqa: E402
import build_lgpl_media  # noqa: E402
import build_tauri_preview  # noqa: E402
import check_desktop_architecture  # noqa: E402
import release_targets  # noqa: E402

COMMIT = "0123456789abcdef0123456789abcdef01234567"


def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_windows_arm64_qnn_target_metadata_and_labs_marker(tmp_path: Path, monkeypatch) -> None:
    registry = json.loads(release_targets.REGISTRY.read_text(encoding="utf-8"))
    withheld = {item["id"]: item for item in registry["withheld_targets"]}
    assert "windows-arm64-qnn" in withheld
    assert withheld["windows-arm64-qnn"]["backend"] == "QNN"
    assert "QTI AI Stack License" in withheld["windows-arm64-qnn"]["reason"]
    assert "armpl_lp64.dll" in withheld["windows-arm64-qnn"]["reason"]

    with pytest.raises(ValueError, match="unknown release target"):
        release_targets.target("windows-arm64-qnn")
    with pytest.raises(ValueError, match="unknown release target"):
        release_targets.update_environment("windows-arm64-qnn", COMMIT)

    artifacts = {item["id"]: item for item in release_targets.artifact_entries("0.8.0-beta")}
    assert "windows-arm64-qnn" not in artifacts
    assert "labs" not in artifacts["windows-x86_64-cpu"]

    # labs: true still sets LOCALSR_BUILD_LABS=1 and carries through to artifact_entries;
    # non-boolean-true labs markers must be rejected by the registry validator.
    labs_registry = json.loads(json.dumps(registry))
    labs_registry["targets"].append(
        {
            "id": "windows-arm64-qnn",
            "portable_zip": True,
            "labs": True,
            "platform": "windows",
            "architecture": "arm64",
            "backend": "QNN",
            "index": "cpu",
            "suffix": "Windows-QNN-arm64.exe",
            "signing": "unsigned-direct-installer",
            "scratch_peak_gib": 20,
            "update": {"backend": "qnn", "kind": "native"},
        }
    )
    labs_path = tmp_path / "labs-targets.json"
    labs_path.write_text(json.dumps(labs_registry), encoding="utf-8")
    monkeypatch.setattr(release_targets, "REGISTRY", labs_path)
    env = release_targets.update_environment("windows-arm64-qnn", COMMIT)
    assert env["LOCALSR_BUILD_LABS"] == "1"
    assert env["LOCALSR_UPDATE_BACKEND"] == "qnn"
    assert env["LOCALSR_ENGINE_ID"].startswith("windows-arm64-qnn-")

    labs_registry["targets"][-1]["labs"] = False
    bad_registry = tmp_path / "targets.json"
    bad_registry.write_text(json.dumps(labs_registry), encoding="utf-8")
    monkeypatch.setattr(release_targets, "REGISTRY", bad_registry)
    with pytest.raises(ValueError, match="labs"):
        release_targets.targets()


def test_windows_arm64_qnn_lock_pairs_cpu_torch_with_qnn_without_directml() -> None:
    spec_file = ROOT / "requirements" / "backend-qnn.in"
    assert spec_file.is_file()
    spec_lines = [
        line.strip()
        for line in spec_file.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    spec_body = "\n".join(spec_lines)
    assert "onnxruntime-qnn==" in spec_body
    assert "onnxruntime==" in spec_body
    assert "onnxruntime-directml" not in spec_body

    lock_file = ROOT / "requirements" / "locks" / "windows-arm64-qnn.txt"
    assert lock_file.is_file()
    lock_text = lock_file.read_text(encoding="utf-8")
    assert "torch==2.13.0+cpu" in lock_text
    assert "onnxruntime==1.31.1" in lock_text
    assert "onnxruntime-qnn==2.9.0" in lock_text
    assert "onnx==1.23.2" in lock_text
    assert "--hash=sha256:" in lock_text
    # onnxruntime-qnn win_arm64 cannot coexist with onnxruntime-directml or x86 OpenVINO.
    assert "onnxruntime-directml" not in lock_text
    assert "onnxruntime-ep-openvino" not in lock_text


def test_backend_wheelhouse_validates_target_architecture() -> None:
    assert backend_wheelhouse.matches_host_architecture("arm64", "ARM64")
    assert backend_wheelhouse.matches_host_architecture("arm64", "aarch64")
    assert backend_wheelhouse.matches_host_architecture("x86_64", "AMD64")
    assert not backend_wheelhouse.matches_host_architecture("arm64", "AMD64")
    assert not backend_wheelhouse.matches_host_architecture("x86_64", "ARM64")


def test_backend_validation_qnn_config_and_directml_mutual_exclusion(monkeypatch) -> None:
    from localsr.core import backend_validation, qnn_devices

    qnn_devices.clear_cache()
    monkeypatch.setitem(sys.modules, "onnx", SimpleNamespace(__version__="1.23.2"))
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime_qnn",
        SimpleNamespace(
            __file__="/tmp/qnn.py",
            __spec__=importlib.machinery.ModuleSpec("onnxruntime_qnn", None),
        ),
    )
    monkeypatch.setattr(qnn_devices, "plugin_registered", lambda: True)

    # Standalone plugin registers cleanly on a CI runner with zero physical NPU devices.
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            __version__="1.31.1",
            __file__="/tmp/ort/__init__.py",
            disable_telemetry_events=lambda: None,
            get_available_providers=lambda: ["CPUExecutionProvider"],
            get_ep_devices=lambda: [],
        ),
    )
    res = backend_validation.probe("QNN")
    assert res["runtime_verified"] is True
    assert res["qnn_devices"] == []
    assert res["hardware_tested"] is False

    # Coexistence with DirectML must be rejected.
    monkeypatch.setitem(
        sys.modules,
        "onnxruntime",
        SimpleNamespace(
            __version__="1.31.1",
            __file__="/tmp/ort/__init__.py",
            disable_telemetry_events=lambda: None,
            get_available_providers=lambda: ["DmlExecutionProvider", "CPUExecutionProvider"],
            get_ep_devices=lambda: [],
        ),
    )
    with pytest.raises(RuntimeError, match="DirectML"):
        backend_validation.probe("QNN")


def test_build_tauri_preview_omits_edit_runtime_on_windows_arm64(
    monkeypatch, tmp_path: Path
) -> None:
    assert build_tauri_preview.supports_edit_runtime("win32", "arm64") is False
    assert build_tauri_preview.supports_edit_runtime("win32", "x86_64") is True
    assert build_tauri_preview.supports_edit_runtime("darwin", "arm64") is True
    assert build_tauri_preview.supports_edit_runtime("linux", "x86_64") is True

    worker_dist = tmp_path / "worker-dist"
    worker_work = tmp_path / "worker-build"
    engine_dir = worker_dist / "engine"
    recorded_cmds: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run(command: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None):
        recorded_cmds.append((list(command), dict(env) if env is not None else None))
        if "PyInstaller" in command:
            engine_dir.mkdir(parents=True, exist_ok=True)
            (engine_dir / "localsr-worker.exe").write_bytes(b"MZ")

    edit_called = False

    def fail_if_edit_called(*_args, **_kwargs):
        nonlocal edit_called
        edit_called = True
        raise AssertionError("build_edit_runtime must not run on Windows ARM64")

    media_helper_calls: list[tuple[Path, str | None, bool]] = []

    def fake_build_windows_media_helper(
        output: Path, *, arch: str | None = None, force: bool = False
    ):
        media_helper_calls.append((output, arch, force))
        return output

    monkeypatch.setattr(build_tauri_preview, "WORKER_DIST", worker_dist)
    monkeypatch.setattr(build_tauri_preview, "WORKER_WORK", worker_work)
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine_dir)
    monkeypatch.setattr(build_tauri_preview.sys, "platform", "win32")
    monkeypatch.setattr(build_tauri_preview, "windows_host", lambda: True)
    monkeypatch.setattr(build_tauri_preview.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(build_tauri_preview, "run", fake_run)
    monkeypatch.setitem(
        sys.modules, "build_edit_runtime", SimpleNamespace(build=fail_if_edit_called)
    )
    monkeypatch.setitem(
        sys.modules,
        "build_windows_media_helper",
        SimpleNamespace(build=fake_build_windows_media_helper),
    )

    build_tauri_preview.build_worker(target="aarch64-pc-windows-msvc", private_preview_media=False)

    assert not edit_called
    assert media_helper_calls == [(engine_dir / "localsr-media.exe", "arm64", True)]
    pyinstaller_calls = [env for cmd, env in recorded_cmds if "PyInstaller" in cmd]
    assert len(pyinstaller_calls) == 1
    assert pyinstaller_calls[0] is not None
    assert pyinstaller_calls[0]["LOCALSR_TARGET_ARCH"] == "arm64"
    assert pyinstaller_calls[0]["LOCALSR_OMIT_EDIT_RUNTIME"] == "1"


def test_build_edit_runtime_never_uses_x64_prebuilt_for_windows_arm64() -> None:
    edit_build = _load_script("build_edit_runtime")
    assert edit_build.prebuilt_asset("win32", "CPU", arch="x86_64") is not None
    assert edit_build.prebuilt_asset("win32", "CPU", arch="arm64") is None
    assert edit_build.prebuilt_asset("win32", "CUDA", arch="arm64") is None


def test_ffmpeg_media_recipe_supports_windows_arm64_clangarm64() -> None:
    args = build_lgpl_media.ffmpeg_configure_args(
        "/c/lm/work/prefix",
        {"decoders": ["vp9"]},
        "Windows",
        arch="arm64",
    )
    assert "--arch=aarch64" in args
    assert "--arch=x86_64" not in args
    assert "--cc=clang" in args
    assert "--cxx=clang++" in args
    assert "-static-libgcc" not in " ".join(args)

    cfg = build_lgpl_media.windows_toolchain_config("arm64")
    assert cfg["msystem"] == "CLANGARM64"
    assert cfg["subdir"] == "clangarm64"
    assert cfg["cc"] == "clang"
    assert cfg["lib_machine"] == "arm64"
    assert cfg["vpx_target"] == "arm64-win64-gcc"
    assert cfg["needs_nasm"] is False


def test_worker_spec_handles_qnn_plugin_and_optional_edit_runtime() -> None:
    spec_text = (ROOT / "packaging" / "tauri_worker.spec").read_text(encoding="utf-8")
    assert "LOCALSR_OMIT_EDIT_RUNTIME" in spec_text
    assert 'find_spec("onnxruntime_qnn")' in spec_text
    assert "onnxruntime-qnn" in spec_text
    assert "QnnHtp.dll" in spec_text


def test_windows_installers_workflow_yaml_and_arm64_labs_job() -> None:
    workflow_path = ROOT / ".github" / "workflows" / "windows-installers.yml"
    raw = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)
    assert "jobs" in parsed

    jobs = parsed["jobs"]
    assert "installer-arm64" in jobs
    arm_job = jobs["installer-arm64"]
    # Withheld in 0.8.0: the job stays dormant in the workflow and is excluded from attach.
    assert arm_job.get("if") is False
    assert arm_job["runs-on"] == "windows-11-arm"
    assert arm_job["env"]["TARGET_ID"] == "windows-arm64-qnn"

    arm_script = "\n".join(str(step.get("run", "")) for step in arm_job["steps"])
    assert "backend_validation" in arm_script
    assert "aarch64-pc-windows-msvc" in arm_script
    assert "--backend QNN" in arm_script
    assert "--architecture arm64" in arm_script
    assert "make_portable_zip.py" in arm_script
    assert "clangarm64" in arm_script.lower() or "mingw-w64-clang-aarch64" in arm_script

    attach = jobs["attach"]
    needs = attach["needs"] if isinstance(attach["needs"], list) else [attach["needs"]]
    assert "installer" in needs
    assert "installer-arm64" not in needs

    violations = check_desktop_architecture.release_package_violations(
        "windows-installers.yml",
        raw,
        check_desktop_architecture.RELEASE_PACKAGE_WORKFLOWS["windows-installers.yml"],
    )
    assert violations == []


def test_release_notes_template_directml_wording_and_arm64_row() -> None:
    table_080 = release_targets.download_table("0.8.0-beta")
    expected_directml = "Windows, AMD or Intel graphics, or NVIDIA older than GTX 16 / RTX 20"
    assert (
        f"| {expected_directml} | `LocalSR-v0.8.0-beta-Windows-DirectML-x86_64.exe` |" in table_080
    )
    assert (
        f"| {expected_directml} | `LocalSR-v0.8.0-beta-Windows-DirectML-x86_64-portable.zip` |"
        in table_080
    )
    # Withheld in 0.8.0: neither the generated table nor the checked-in notes offer Windows ARM64 QNN.
    assert "Windows-QNN-arm64" not in table_080

    # Pre-0.8.0 tables keep the updated DirectML wording without fabricating an ARM64 build.
    table_074 = release_targets.download_table("0.7.4-beta")
    assert expected_directml in table_074
    assert "Windows-QNN-arm64" not in table_074

    # Checked-in 0.8.0 release notes and download docs carry the updated DirectML wording
    # and omit the withheld Windows ARM64 QNN package.
    notes_080 = (ROOT / "docs" / "releases" / "v0.8.0-beta.md").read_text(encoding="utf-8")
    assert expected_directml in notes_080
    assert "Windows-QNN-arm64" not in notes_080
    download_doc = (ROOT / "docs" / "download.md").read_text(encoding="utf-8")
    assert expected_directml in download_doc


def test_checked_in_080_release_notes_list_every_published_package_and_portable_zip() -> None:
    notes_080 = (ROOT / "docs" / "releases" / "v0.8.0-beta.md").read_text(encoding="utf-8")
    for entry in release_targets.artifact_entries("0.8.0-beta"):
        assert entry["filename"] in notes_080, entry["id"]
        portable = entry.get("portable_zip")
        if portable:
            assert portable in notes_080, entry["id"]


def test_repo_docs_contain_no_complete_german_or_disparaging_competitor_claims() -> None:
    banned_phrases = (
        "complete german",
        "vollständige deutsche",
        "upscayl is weak",
        "aren't very good on real camera detail",
        "schwache resultate",
    )
    doc_paths = [
        ROOT / "CHANGELOG.md",
        ROOT / "README.md",
        ROOT / "KNOWN_LIMITATIONS.md",
        *sorted(
            path
            for path in (ROOT / "docs").rglob("*.md")
            if "design" not in path.relative_to(ROOT / "docs").parts
        ),
    ]
    offenders: list[str] = []
    for path in doc_paths:
        lowered = path.read_text(encoding="utf-8").lower()
        for phrase in banned_phrases:
            if phrase in lowered:
                offenders.append(f"{path.relative_to(ROOT).as_posix()}: {phrase}")
    assert offenders == []


def _step_index(steps: list[dict], predicate, description: str) -> int:
    matches = [idx for idx, step in enumerate(steps) if predicate(step)]
    assert len(matches) == 1, f"expected 1 step matching {description}, found {matches}"
    return matches[0]


def test_release_workflows_upload_only_after_all_gates_and_prune_linux_upgrade_probe() -> None:
    windows_raw = (ROOT / ".github" / "workflows" / "windows-installers.yml").read_text(
        encoding="utf-8"
    )
    windows = yaml.safe_load(windows_raw)
    win_steps = windows["jobs"]["installer"]["steps"]

    win_pkg_upload = _step_index(
        win_steps,
        lambda s: (
            str(s.get("uses", "")).startswith("actions/upload-artifact@")
            and (s.get("with") or {}).get("name") == "${{ matrix.id }}"
        ),
        "windows package upload",
    )
    win_report_upload = _step_index(
        win_steps,
        lambda s: (
            str(s.get("uses", "")).startswith("actions/upload-artifact@")
            and (s.get("with") or {}).get("name") == "reports-${{ matrix.id }}"
        ),
        "windows report upload",
    )
    win_log_upload = _step_index(
        win_steps,
        lambda s: (
            str(s.get("uses", "")).startswith("actions/upload-artifact@")
            and (s.get("with") or {}).get("name") == "logs-${{ matrix.id }}"
        ),
        "windows failure log upload",
    )
    win_build_gate = _step_index(
        win_steps,
        lambda s: (
            "smoke_tauri_installer.py" in str(s.get("run", ""))
            and "build_source_bundle.py" in str(s.get("run", ""))
        ),
        "windows build/smoke gate",
    )
    win_upgrade_gate = _step_index(
        win_steps,
        lambda s: (
            "upgrade_check.py" in str(s.get("run", "")) and "--update-from" in str(s.get("run", ""))
        ),
        "windows upgrade/uninstall gate",
    )
    win_standard_user_gate = _step_index(
        win_steps,
        lambda s: "New-LocalUser" in str(s.get("run", "")),
        "windows standard-user gate",
    )

    for gate_idx in (win_build_gate, win_upgrade_gate, win_standard_user_gate):
        assert win_pkg_upload > gate_idx
        assert win_report_upload > gate_idx
    assert win_steps[win_log_upload].get("if") == "failure()"
    assert win_steps[win_pkg_upload].get("if") is None
    assert win_steps[win_report_upload].get("if") is None

    linux_raw = (ROOT / ".github" / "workflows" / "linux-appimages.yml").read_text(encoding="utf-8")
    linux = yaml.safe_load(linux_raw)
    linux_steps = linux["jobs"]["appimage"]["steps"]

    linux_pkg_upload = _step_index(
        linux_steps,
        lambda s: (
            str(s.get("uses", "")).startswith("actions/upload-artifact@")
            and (s.get("with") or {}).get("name") == "${{ matrix.id }}"
        ),
        "linux package upload",
    )
    linux_report_upload = _step_index(
        linux_steps,
        lambda s: (
            str(s.get("uses", "")).startswith("actions/upload-artifact@")
            and (s.get("with") or {}).get("name") == "reports-${{ matrix.id }}"
        ),
        "linux report upload",
    )
    linux_appimage_gate = _step_index(
        linux_steps,
        lambda s: "verify_appimage_window.py" in str(s.get("run", "")),
        "linux AppImage gate",
    )
    linux_deb_gate = _step_index(
        linux_steps,
        lambda s: "verify_deb_dependencies.py" in str(s.get("run", "")),
        "linux deb gate",
    )
    linux_upgrade_gate = _step_index(
        linux_steps,
        lambda s: "upgrade_check.py" in str(s.get("run", "")),
        "linux CPU upgrade probe gate",
    )

    for gate_idx in (linux_appimage_gate, linux_deb_gate, linux_upgrade_gate):
        assert linux_pkg_upload > gate_idx
        assert linux_report_upload > gate_idx
    assert linux_steps[linux_pkg_upload].get("if") is None
    assert linux_steps[linux_report_upload].get("if") is None

    # Linux CPU upgrade probe prunes old cargo targets alongside its probe cache.
    linux_upgrade_run = str(linux_steps[linux_upgrade_gate]["run"])
    assert "--probe-cache /mnt/lsr/upgrade-probe-cache" in linux_upgrade_run
    assert "--prune-cargo-target" in linux_upgrade_run


@pytest.mark.parametrize(
    ("workflow_name", "expected_pattern"),
    [
        ("windows-installers.yml", "windows-*"),
        ("linux-appimages.yml", "linux-*"),
    ],
)
def test_release_attach_jobs_require_success_stage_on_mnt_and_retry_uploads(
    workflow_name: str, expected_pattern: str
) -> None:
    parsed = yaml.safe_load(
        (ROOT / ".github" / "workflows" / workflow_name).read_text(encoding="utf-8")
    )
    attach = parsed["jobs"]["attach"]
    condition = str(attach.get("if", ""))
    assert "success()" in condition
    assert "inputs.release_tag != ''" in condition
    assert "cancelled()" not in condition
    assert "always()" not in condition
    assert "failure()" not in condition

    steps = attach["steps"]
    checkout_idx = _step_index(
        steps,
        lambda s: str(s.get("uses", "")).startswith("actions/checkout@"),
        f"{workflow_name} attach checkout",
    )
    assert (steps[checkout_idx].get("with") or {}).get("persist-credentials") is False

    stage_idx = _step_index(
        steps,
        lambda s: (
            "/mnt/assets" in str(s.get("run", ""))
            and "ln -s /mnt/assets assets" in str(s.get("run", ""))
        ),
        f"{workflow_name} large-disk staging",
    )
    download_idx = _step_index(
        steps,
        lambda s: str(s.get("uses", "")).startswith("actions/download-artifact@"),
        f"{workflow_name} download-artifact",
    )
    upload_idx = _step_index(
        steps,
        lambda s: "upload_release_assets.py" in str(s.get("run", "")),
        f"{workflow_name} retried release upload",
    )

    assert checkout_idx < stage_idx < download_idx < upload_idx
    download_with = steps[download_idx].get("with") or {}
    assert download_with.get("path") == "assets"
    assert download_with.get("pattern") == expected_pattern
    assert download_with.get("merge-multiple") is True

    upload_run = str(steps[upload_idx]["run"])
    assert "gh release upload" not in upload_run
    if workflow_name == "windows-installers.yml":
        assert '[ -f "$installer.sha256" ]' in upload_run
        assert '[ -f "$installer.smoke.json" ]' in upload_run

    # Preserve the single-artifact recovery workflow.
    recovery = yaml.safe_load(
        (ROOT / ".github" / "workflows" / "attach-release-assets.yml").read_text(encoding="utf-8")
    )
    assert "attach" in recovery["jobs"]
    assert "artifact" in recovery[True]["workflow_dispatch"]["inputs"]


def test_upload_release_assets_retries_missing_and_verifies_after_last_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    uploader = _load_script("upload_release_assets")
    first = tmp_path / "pkg-a.bin"
    second = tmp_path / "pkg-b.bin"
    first.write_bytes(b"alpha-payload")
    second.write_bytes(b"beta-payload")
    digest_a = uploader.sha256_digest(first)
    digest_b = uploader.sha256_digest(second)

    published: list[dict[str, str]] = []
    upload_calls: list[list[str]] = []

    def fake_release_assets(repo: str, tag: str) -> list[dict[str, str]]:
        assert repo == "owner/repo"
        assert tag == "v0.8.0-beta"
        return list(published)

    def fake_run(command: list[str], *, check: bool = False):
        assert check is False
        upload_calls.append(list(command))
        if len(upload_calls) == 1:
            # First attempt partially succeeds (only pkg-a lands with matching digest).
            published.append({"name": first.name, "digest": digest_a, "state": "uploaded"})
            return SimpleNamespace(returncode=1)
        # Final attempt lands pkg-b; a final digest check must observe it and succeed.
        published.append({"name": second.name, "digest": digest_b, "state": "uploaded"})
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(uploader.release_asset_lookup, "release_assets", fake_release_assets)
    monkeypatch.setattr(uploader.subprocess, "run", fake_run)
    monkeypatch.setattr(uploader.time, "sleep", lambda _: None)

    missing = uploader.upload_assets(
        "owner/repo", "v0.8.0-beta", [first, second], max_attempts=2, retry_delay=0.0
    )
    assert missing == []
    assert len(upload_calls) == 2
    assert str(first) in upload_calls[0] and str(second) in upload_calls[0]
    assert str(first) not in upload_calls[1] and str(second) in upload_calls[1]


def test_upload_release_assets_fails_when_digest_missing_after_last_attempt(
    tmp_path: Path, monkeypatch
) -> None:
    uploader = _load_script("upload_release_assets")
    asset = tmp_path / "pkg.bin"
    asset.write_bytes(b"expected-bytes")

    upload_calls: list[list[str]] = []
    lookup_count = 0

    def fake_release_assets(_repo: str, _tag: str) -> list[dict[str, str]]:
        nonlocal lookup_count
        lookup_count += 1
        # Wrong digest / non-uploaded state must never be accepted.
        return [
            {"name": asset.name, "digest": "sha256:" + "0" * 64, "state": "uploaded"},
            {"name": asset.name, "digest": uploader.sha256_digest(asset), "state": "starter"},
        ]

    def fake_run(command: list[str], *, check: bool = False):
        upload_calls.append(list(command))
        return SimpleNamespace(returncode=1)

    monkeypatch.setattr(uploader.release_asset_lookup, "release_assets", fake_release_assets)
    monkeypatch.setattr(uploader.subprocess, "run", fake_run)
    monkeypatch.setattr(uploader.time, "sleep", lambda _: None)

    exit_code = uploader.main(
        ["owner/repo", "v0.8.0-beta", str(asset), "--max-attempts", "3", "--retry-delay", "0"]
    )
    assert exit_code == 1
    assert len(upload_calls) == 3
    # Initial check + one digest verification after each of the 3 attempts.
    assert lookup_count == 4


@pytest.mark.parametrize("failed_lookup", ["initial", "verification"])
def test_upload_release_assets_retries_transient_listing_failure(
    tmp_path: Path, monkeypatch, failed_lookup: str
) -> None:
    uploader = _load_script("upload_release_assets")
    asset = tmp_path / "pkg.bin"
    asset.write_bytes(b"expected-bytes")
    published = [{"name": asset.name, "digest": uploader.sha256_digest(asset), "state": "uploaded"}]
    lookup_error = subprocess.CalledProcessError(1, ["gh", "api"])
    listings = iter(
        [lookup_error, [], published]
        if failed_lookup == "initial"
        else [[], lookup_error, published]
    )
    upload_calls: list[list[str]] = []

    def fake_release_assets(_repo: str, _tag: str) -> list[dict[str, str]]:
        listing = next(listings)
        if isinstance(listing, subprocess.CalledProcessError):
            raise listing
        return listing

    def fake_run(command: list[str], *, check: bool = False):
        upload_calls.append(list(command))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(uploader.release_asset_lookup, "release_assets", fake_release_assets)
    monkeypatch.setattr(uploader.subprocess, "run", fake_run)
    assert uploader.upload_assets("owner/repo", "v1", [asset], retry_delay=0) == []
    assert len(upload_calls) == 1


@pytest.mark.parametrize("failed_lookup", ["initial", "verification"])
def test_upload_release_assets_bounds_listing_retries(
    tmp_path: Path, monkeypatch, failed_lookup: str
) -> None:
    uploader = _load_script("upload_release_assets")
    asset = tmp_path / "pkg.bin"
    asset.write_bytes(b"expected-bytes")
    lookup_count = 0
    upload_calls: list[list[str]] = []

    def fake_release_assets(_repo: str, _tag: str) -> list[dict[str, str]]:
        nonlocal lookup_count
        lookup_count += 1
        if failed_lookup == "verification" and lookup_count == 1:
            return []
        raise subprocess.CalledProcessError(1, ["gh", "api"])

    def fake_run(command: list[str], *, check: bool = False):
        upload_calls.append(list(command))
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(uploader.release_asset_lookup, "release_assets", fake_release_assets)
    monkeypatch.setattr(uploader.subprocess, "run", fake_run)
    with pytest.raises(subprocess.CalledProcessError):
        uploader.upload_assets("owner/repo", "v1", [asset], max_attempts=3, retry_delay=0)
    assert lookup_count == (3 if failed_lookup == "initial" else 4)
    assert len(upload_calls) == (0 if failed_lookup == "initial" else 1)


def test_upload_release_assets_skips_already_uploaded_and_rejects_duplicate_names(
    tmp_path: Path, monkeypatch
) -> None:
    uploader = _load_script("upload_release_assets")
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    file_a = dir_a / "same.bin"
    file_b = dir_b / "same.bin"
    file_a.write_bytes(b"one")
    file_b.write_bytes(b"two")

    with pytest.raises(ValueError, match="duplicate"):
        uploader.upload_assets("owner/repo", "v0.8.0-beta", [file_a, file_b])

    upload_calls: list[list[str]] = []
    monkeypatch.setattr(
        uploader.release_asset_lookup,
        "release_assets",
        lambda _r, _t: [
            {"name": file_a.name, "digest": uploader.sha256_digest(file_a), "state": "uploaded"}
        ],
    )
    monkeypatch.setattr(
        uploader.subprocess,
        "run",
        lambda cmd, **kwargs: upload_calls.append(list(cmd)) or SimpleNamespace(returncode=0),
    )

    assert uploader.upload_assets("owner/repo", "v0.8.0-beta", [file_a]) == []
    assert upload_calls == []


def test_linux_engine_chunks_gets_the_engine_folder_without_the_build_symlink() -> None:
    # CI links build/ to /mnt/lsr/build, and engine-chunks opens every path component
    # without following links, so a path through build/ fails with "not a plain directory".
    raw = (ROOT / ".github" / "workflows" / "linux-appimages.yml").read_text(encoding="utf-8")
    assert "ln -s /mnt/lsr/build build" in raw
    block = raw.split('"$CARGO_TARGET_DIR/release/engine-chunks" build', 1)[1].split("verify", 1)[0]
    engine_dir = block.split("--engine-dir", 1)[1].split("\\", 1)[0].strip()
    assert "$GITHUB_WORKSPACE/build/" not in engine_dir
    assert engine_dir.strip('"').startswith("/mnt/lsr/build/")


@pytest.mark.parametrize("name", ["linux-appimages.yml", "windows-installers.yml"])
def test_release_builds_take_the_leaderboard_address_from_a_repository_variable(name: str) -> None:
    # The leaderboard is a compile-time switch (LOCALSR_LEADERBOARD_URL). Reading it from a
    # repository variable lets the release turn the board on without a code change; unset, the
    # value is empty and the app has no board (commands.rs leaderboard_endpoint).
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    builds = {
        job_id: job
        for job_id, job in workflow["jobs"].items()
        if any("build_tauri_preview.py" in str(step.get("run", "")) for step in job["steps"])
    }
    assert builds
    for job_id, job in builds.items():
        assert job.get("env", {}).get("LOCALSR_LEADERBOARD_URL") == (
            "${{ vars.LOCALSR_LEADERBOARD_URL }}"
        ), job_id


@pytest.mark.parametrize("name", ["linux-appimages.yml", "windows-installers.yml"])
def test_attached_release_builds_require_leaderboard_address_before_building(name: str) -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8"))
    for job_id, job in workflow["jobs"].items():
        if not any("build_tauri_preview.py" in str(step.get("run", "")) for step in job["steps"]):
            continue
        # The guard must precede checkout, dependencies and build steps, and
        # must be skipped for artifact-only runs or when the address is set.
        guard = job["steps"][0]
        assert guard.get("if") == (
            "${{ inputs.release_tag != '' && vars.LOCALSR_LEADERBOARD_URL == '' }}"
        ), job_id
        assert "LOCALSR_LEADERBOARD_URL" in guard["run"]
        assert guard["run"].splitlines()[-1] == "exit 1"


@pytest.mark.parametrize(
    "step_name",
    ["Build, verify and smoke-test the AppImage", "Build, verify and smoke-test the CPU .deb"],
)
def test_linux_nvidia_redistribution_checks_fail_the_step(step_name: str) -> None:
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/linux-appimages.yml").read_text(encoding="utf-8")
    )
    step = next(
        step for step in workflow["jobs"]["appimage"]["steps"] if step.get("name") == step_name
    )
    code = step["run"]
    check = code.index("python scripts/verify_nvidia_redistributables.py")
    assert "set -o pipefail" in code[:check].splitlines() or step.get("shell") == "bash"


def test_btier_workflow_jobs_hotfix_skip_and_isolation() -> None:
    linux_raw = (ROOT / ".github/workflows/linux-appimages.yml").read_text(encoding="utf-8")
    linux = yaml.safe_load(linux_raw)
    linux_inputs = linux[True]["workflow_dispatch"]["inputs"]
    assert "labs" in linux_inputs
    assert linux_inputs["labs"]["type"] == "boolean"
    assert linux_inputs["labs"]["default"] is True

    linux_jobs = linux["jobs"]
    assert "appimage-labs" in linux_jobs
    assert "attach-labs" in linux_jobs
    assert linux_jobs["appimage-labs"].get("continue-on-error") is True
    assert "inputs.labs" in str(linux_jobs["appimage-labs"].get("if", ""))
    assert linux_jobs["attach-labs"].get("continue-on-error") is True
    assert linux_jobs["attach-labs"].get("permissions") == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }

    linux_attach = linux_jobs["attach"]
    linux_attach_needs = (
        linux_attach["needs"]
        if isinstance(linux_attach["needs"], list)
        else [linux_attach["needs"]]
    )
    assert linux_attach_needs == ["appimage"]
    linux_attach_run = "\n".join(str(s.get("run", "")) for s in linux_attach["steps"])
    assert ".smoke.json" in linux_attach_run and ".sha256" in linux_attach_run

    win_raw = (ROOT / ".github/workflows/windows-installers.yml").read_text(encoding="utf-8")
    win = yaml.safe_load(win_raw)
    win_inputs = win[True]["workflow_dispatch"]["inputs"]
    assert "labs" in win_inputs
    assert win_inputs["labs"]["type"] == "boolean"
    assert win_inputs["labs"]["default"] is True

    win_jobs = win["jobs"]
    assert "installer-labs" in win_jobs
    assert "attach-labs" in win_jobs
    assert win_jobs["installer-labs"].get("continue-on-error") is True
    assert "inputs.labs" in str(win_jobs["installer-labs"].get("if", ""))
    assert win_jobs["attach-labs"].get("continue-on-error") is True
    assert win_jobs["attach-labs"].get("permissions") == {
        "contents": "write",
        "id-token": "write",
        "attestations": "write",
    }

    win_attach = win_jobs["attach"]
    win_attach_needs = (
        win_attach["needs"] if isinstance(win_attach["needs"], list) else [win_attach["needs"]]
    )
    assert win_attach_needs == ["installer"]

    mac_script = (ROOT / "scripts/release_macos_beta.sh").read_text(encoding="utf-8")
    assert "LOCALSR_SKIP_LABS" in mac_script
    assert "--platform macos --tier B" in mac_script

    docs = (ROOT / "docs/releasing.md").read_text(encoding="utf-8")
    assert "Tier A" in docs and "Tier B" in docs
    assert "labs=false" in docs or "labs: false" in docs


def test_macos_x86_64_cpu_registry_entry_labs_env_and_engine_id_lock(tmp_path: Path) -> None:
    entry = release_targets.target("macos-x86_64-cpu")
    assert entry["tier"] == "B"
    assert entry["labs"] is True
    assert entry["platform"] == "macos"
    assert entry["architecture"] == "x86_64"
    assert entry["backend"] == "CPU"
    assert entry["index"] == ""
    assert entry["suffix"] == "macOS-x86_64-Labs.dmg"
    assert entry["signing"] == "developer-id-notarized"
    assert entry["update"] == {"backend": "cpu", "kind": "native"}
    assert release_targets.platform_key(entry) == "darwin-x86_64-cpu-native"

    assert "macos-x86_64-cpu" in [t["id"] for t in release_targets.optional_targets()]
    assert "macos-x86_64-cpu" in [t["id"] for t in release_targets.optional_feed_targets()]
    assert "macos-x86_64-cpu" not in [t["id"] for t in release_targets.required_targets()]
    assert "macos-x86_64-cpu" not in [t["id"] for t in release_targets.required_feed_targets()]
    assert [
        t["id"] for t in release_targets.matrix("macos", "0.8.0-beta", tier="B")["include"]
    ] == ["macos-x86_64-cpu"]
    assert [
        t["id"] for t in release_targets.matrix("macos", "0.8.0-beta", tier="A")["include"]
    ] == ["macos-arm64-mps"]

    env = release_targets.update_environment("macos-x86_64-cpu", COMMIT)
    assert env["LOCALSR_BUILD_LABS"] == "1"
    assert env["LOCALSR_UPDATE_BACKEND"] == "cpu"
    assert env["LOCALSR_UPDATE_KIND"] == "native"
    assert env["LOCALSR_ENGINE_ID"].startswith("macos-x86_64-cpu-")

    artifacts = {item["id"]: item for item in release_targets.artifact_entries("0.8.0-beta")}
    intel = artifacts["macos-x86_64-cpu"]
    assert intel["tier"] == "B"
    assert intel["optional"] is True
    assert intel["labs"] is True
    assert intel["update_target"] == "darwin-x86_64-cpu-native"
    assert intel["filename"] == "LocalSR-v0.8.0-beta-macOS-x86_64-Labs.dmg"

    # engine_id for macos-x86_64-cpu hashes requirements/locks/macos-x86_64-cpu.txt, not uv.lock.
    lock_rel = Path("requirements/locks/macos-x86_64-cpu.txt")
    # Build a minimal scratch root mirroring engine inputs so we can mutate the Intel lock.
    import shutil

    for rel in (
        "src/localsr",
        "packaging/tauri_worker.spec",
        "packaging/worker_entrypoint.py",
        "packaging/hooks",
        "packaging/ffmpeg",
        "packaging/nvidia",
        "packaging/macos/worker-entitlements.plist",
        "packaging/macos/media-helper",
        "requirements/build-tools.txt",
        "scripts/backend_wheelhouse.py",
        "scripts/build_tauri_preview.py",
        "scripts/build_edit_runtime.py",
        "packaging/patches",
        "scripts/build_media_helper.py",
        "scripts/build_source_bundle.py",
        "scripts/thin_macho_binaries.py",
        "scripts/collapse_engine_links.py",
        "scripts/collect_xpu_runtime.py",
        "scripts/collect_win_rocm_runtime.py",
        "scripts/filter_macho_architecture.py",
        "uv.lock",
        str(lock_rel),
    ):
        src = ROOT / rel
        dst = tmp_path / rel
        if src.is_dir():
            shutil.copytree(src, dst)
        else:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    id_before = release_targets.engine_id(entry, COMMIT, root=tmp_path)
    (tmp_path / lock_rel).write_text(
        (tmp_path / lock_rel).read_text(encoding="utf-8") + "\n# changed\n",
        encoding="utf-8",
    )
    id_after_lock = release_targets.engine_id(entry, COMMIT, root=tmp_path)
    assert id_after_lock != id_before


def test_signing_field_matches_what_the_release_tooling_does(tmp_path: Path, monkeypatch) -> None:
    # The Windows installers are built without --require-signing and no Authenticode
    # certificate, so the registry must not claim a valid Authenticode signature for them.
    windows = (ROOT / ".github" / "workflows" / "windows-installers.yml").read_text(
        encoding="utf-8"
    )
    assert "--require-signing" not in windows
    assert "WINDOWS_CERTIFICATE_THUMBPRINT" not in windows
    for entry in release_targets.targets():
        assert entry["signing"] == release_targets.SIGNING_BY_PLATFORM[entry["platform"]]
    assert release_targets.SIGNING_BY_PLATFORM["windows"] == "unsigned-direct-installer"

    # The public beta register names the same claim for the same packages.
    public = json.loads((ROOT / "ci" / "public-beta-release.json").read_text(encoding="utf-8"))
    for entry in public["targets"]:
        if entry["platform"] == "windows":
            assert entry["signing"] == "unsigned-direct-installer", entry["id"]

    # A registry entry that claims more than the tooling does is refused.
    registry = json.loads((ROOT / "ci" / "tauri-targets.json").read_text(encoding="utf-8"))
    windows_entry = next(t for t in registry["targets"] if t["platform"] == "windows")
    windows_entry["signing"] = "authenticode-valid"
    bad = tmp_path / "targets.json"
    bad.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setattr(release_targets, "REGISTRY", bad)
    with pytest.raises(ValueError, match="signing must be 'unsigned-direct-installer'"):
        release_targets.targets()
