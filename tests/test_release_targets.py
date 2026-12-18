"""Windows on ARM64 (Snapdragon QNN Labs) target, lockfile, build rules, CI, and release table tests."""

from __future__ import annotations

import importlib.machinery
import importlib.util
import json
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
            "signing": "authenticode-valid",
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

    monkeypatch.setattr(build_tauri_preview, "WORKER_DIST", worker_dist)
    monkeypatch.setattr(build_tauri_preview, "WORKER_WORK", worker_work)
    monkeypatch.setattr(build_tauri_preview, "ENGINE_DIR", engine_dir)
    monkeypatch.setattr(build_tauri_preview.sys, "platform", "win32")
    monkeypatch.setattr(build_tauri_preview.os, "name", "nt")
    monkeypatch.setattr(build_tauri_preview.shutil, "which", lambda name: "/bin/" + name)
    monkeypatch.setattr(build_tauri_preview, "run", fake_run)
    monkeypatch.setitem(
        sys.modules, "build_edit_runtime", SimpleNamespace(build=fail_if_edit_called)
    )

    build_tauri_preview.build_worker(target="aarch64-pc-windows-msvc", private_preview_media=False)

    assert not edit_called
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
