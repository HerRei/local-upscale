from __future__ import annotations

import importlib.util
import json
import shutil
import struct
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The release under test; bump_version.py moves it, these tests follow.
VERSION = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def load_script(path: Path):
    module_name = "_ci_test_" + path.stem
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    # Match `python scripts/tool.py` without relying on another test module
    # to leave the scripts directory on the global import path.
    original_path = sys.path[:]
    try:
        sys.path.insert(0, str(path.parent))
        spec.loader.exec_module(module)
    finally:
        sys.path[:] = original_path
    return module


macho_tree = load_script(ROOT / "scripts" / "verify_macho_tree.py")
release_version = load_script(ROOT / "scripts" / "check_release_version.py")
public_beta = load_script(ROOT / "scripts" / "check_public_beta.py")
beta_readiness = load_script(ROOT / "scripts" / "check_beta_readiness.py")


def thin_macho(cpu: int) -> bytes:
    return b"\xcf\xfa\xed\xfe" + struct.pack("<I", cpu) + bytes(64)


def test_macho_tree_excludes_build_tool_fixtures(tmp_path: Path):
    runtime = tmp_path / "runtime"
    fixture = tmp_path / "delocate" / "tests" / "data"
    runtime.mkdir()
    fixture.mkdir(parents=True)
    (runtime / "extension.so").write_bytes(thin_macho(0x0100000C))
    (fixture / "single-arch.dylib").write_bytes(thin_macho(0x01000007))

    report = macho_tree.inspect(
        tmp_path,
        {"arm64"},
        None,
        ("delocate/tests/data/*",),
    )

    assert report["result"] == "PASS"
    assert report["native_binary_count"] == 1
    assert report["excluded_patterns"] == ["delocate/tests/data/*"]


def test_release_metadata_is_synchronized():
    assert public_beta.check(f"v{VERSION}", ROOT) == VERSION
    table = json.loads(
        (ROOT / "desktop/src-tauri/resources/autopilot.json").read_text(encoding="utf-8")
    )
    if table["measured"] is not True:
        # Suggestions' pilot table is not measured, and no release ships it.
        with pytest.raises(ValueError, match="autopilot.json is not measured yet"):
            release_version.check(f"v{VERSION}", ROOT)
        return
    assert release_version.check(f"v{VERSION}", ROOT) == VERSION


@pytest.mark.parametrize("require_ready", [False, True])
def test_readiness_cli_passes_the_beta_policy_and_keeps_signing_open(require_ready):
    command = [sys.executable, "-B", str(ROOT / "scripts/check_beta_readiness.py")]
    if require_ready:
        command.append("--require-beta-ready")
    result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=False)
    # The blockers outside the register are the hosted files' revisions (Reflections, Qwen Small).
    pinned = not beta_readiness.hosted_file_blockers(ROOT)
    assert result.returncode == (0 if pinned or not require_ready else 1), (
        result.stdout + result.stderr
    )
    assert f"register valid for v{VERSION}: 0 blocking" in result.stdout
    # Signing and the Store stay listed, as an open decision that does not block a beta.
    assert "Optional windows-signing-and-store: decision-required" in result.stdout


def copy_release_metadata(destination: Path) -> None:
    paths = [
        "pyproject.toml",
        "src/localsr/__init__.py",
        "README.md",
        "CHANGELOG.md",
        "docs/releasing.md",
        "desktop/package.json",
        "desktop/package-lock.json",
        "desktop/src-tauri/Cargo.toml",
        "desktop/src-tauri/Cargo.lock",
        "desktop/src-tauri/tauri.conf.json",
        "ci/tauri-targets.json",
        "ci/tauri-release-artifacts.json",
        "ci/public-beta-release.json",
        "ci/public-beta-readiness.json",
        "packaging/updates/production.pub",
        f"docs/releases/v{VERSION}.md",
    ]
    for relative in paths:
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / relative, path)


def test_public_beta_rejects_wrong_tag_missing_backend_and_stale_lock(tmp_path):
    copy_release_metadata(tmp_path)
    with pytest.raises(ValueError, match="tag"):
        public_beta.check("v0.0.12-alpha", tmp_path)
    plan_path = tmp_path / "ci/public-beta-release.json"
    original = plan_path.read_text()
    plan = json.loads(original)
    plan["targets"].pop()
    plan_path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="every registered backend"):
        public_beta.check(root=tmp_path)
    plan_path.write_text(original)
    lock_path = tmp_path / "desktop/package-lock.json"
    lock = json.loads(lock_path.read_text())
    lock["packages"][""]["version"] = "0.0.12-alpha"
    lock_path.write_text(json.dumps(lock))
    with pytest.raises(ValueError, match="versions disagree"):
        public_beta.check(root=tmp_path)


@pytest.mark.parametrize(
    "placeholder",
    [
        "Work in progress.",
        "- **Work in progress.** These notes grow as features land.",
    ],
)
def test_public_beta_rejects_placeholder_release_notes(tmp_path, placeholder):
    copy_release_metadata(tmp_path)
    notes = tmp_path / f"docs/releases/v{VERSION}.md"
    notes.write_text(f"# LocalSR v{VERSION}\n\n## What changed\n\n{placeholder}\n")
    with pytest.raises(ValueError, match="Work in progress"):
        public_beta.check(root=tmp_path)


def test_beta_readiness_register_is_valid_and_honest():
    data = beta_readiness.validate(ROOT / "ci" / "public-beta-readiness.json", ROOT)
    assert data["release"] == VERSION
    assert data["beta_ready"] is True
    gates = {gate["id"]: gate for gate in data["gates"]}
    statuses = {gate_id: gate["status"] for gate_id, gate in gates.items()}
    assert statuses["batch-rendering-and-comparison"] == "manual-pass"
    assert statuses["publication-and-certification"] == "manual-pass"
    assert statuses["hdr-and-temporal-quality"] == "labs"
    # A beta may ship unsigned and partly untested only while the register says so.
    assert "not code-signed" in gates["windows-packages"]["summary"]
    assert "labelled untested" in gates["linux-packages"]["summary"]
    assert statuses["windows-signing-and-store"] == "decision-required"
    assert not gates["windows-signing-and-store"]["blocking"]
    assert not next(gate for gate in data["gates"] if gate["id"] == "hdr-and-temporal-quality")[
        "blocking"
    ]


def _readiness_root(
    tmp_path,
    revision: str,
    small_revision: str | None = None,
    faces_revision: str | None = None,
) -> Path:
    scripts = tmp_path / "scripts"
    scripts.mkdir(parents=True)
    source = (ROOT / "scripts" / "refresh_edit_catalog.py").read_text(encoding="utf-8")
    lines = []
    for line in source.splitlines():
        if line.startswith("LOCALSR_MODELS_REVISION ="):
            line = f'LOCALSR_MODELS_REVISION = "{revision}"'
        elif line.startswith("QWEN_SMALL_REVISION ="):
            line = f'QWEN_SMALL_REVISION = "{small_revision or revision}"'
        lines.append(line)
    (scripts / "refresh_edit_catalog.py").write_text("\n".join(lines), encoding="utf-8")
    catalog = tmp_path / "src" / "localsr" / "core"
    catalog.mkdir(parents=True)
    (catalog / "model_catalog.py").write_text(
        f'FACES_MODEL_REVISION = "{faces_revision or revision}"\n', encoding="utf-8"
    )
    return tmp_path


def test_release_readiness_blocks_while_the_hosted_files_have_no_revision(tmp_path):
    unset = _readiness_root(tmp_path / "unset", "revision-not-set")
    blockers = beta_readiness.hosted_file_blockers(unset)
    assert [item.split(":")[0] for item in blockers] == [
        "hosted-windowseat-files",
        "hosted-qwen-small-file",
        "hosted-faces-model",
    ]
    pinned = _readiness_root(tmp_path / "pinned", "0123456789abcdef0123456789abcdef01234567")
    assert beta_readiness.hosted_file_blockers(pinned) == []
    # Each hosted file has its own revision: the Qwen Small file alone unset still blocks.
    small = _readiness_root(
        tmp_path / "small", "0123456789abcdef0123456789abcdef01234567", "revision-not-set"
    )
    blockers = beta_readiness.hosted_file_blockers(small)
    assert len(blockers) == 1 and blockers[0].startswith("hosted-qwen-small-file:")
    # So does the Faces model until FACES_MODEL_REVISION is set to the release upload commit.
    faces = _readiness_root(
        tmp_path / "faces",
        "0123456789abcdef0123456789abcdef01234567",
        faces_revision="revision-not-set",
    )
    blockers = beta_readiness.hosted_file_blockers(faces)
    assert len(blockers) == 1 and blockers[0].startswith("hosted-faces-model:")


def test_the_real_catalog_hosted_models_pass_and_held_vintage_models_stay_out():
    from localsr.core.model_catalog import (
        CATALOG_BY_ID,
        FACES_MODEL_REVISION,
        LOCALSR_MODELS_V2_RELEASE,
        LOCALSR_VINTAGE_MODELS_RELEASE,
        MODEL_CATALOG,
    )

    model = CATALOG_BY_ID["localsr_faces_x1"]
    assert FACES_MODEL_REVISION == "v1"
    assert f"/releases/download/{FACES_MODEL_REVISION}/" in model.download_url
    assert model.size_bytes == 68_510_420
    assert model.sha256 == "bd27f3bc34bd04a9b8b15435e4530947aa201ac8481cd131f0696ec71b689527"
    assert LOCALSR_MODELS_V2_RELEASE == "v2"
    assert LOCALSR_VINTAGE_MODELS_RELEASE == "revision-not-set"
    blockers = beta_readiness.hosted_file_blockers(ROOT)
    assert not any(item.startswith("hosted-faces-model:") for item in blockers)
    assert not any(item.startswith("hosted-own-sr-v2-models:") for item in blockers)
    assert not any(item.startswith("hosted-diagnosis-model:") for item in blockers)
    assert blockers == []
    assert not any(model.model_id.startswith("localsr_film") for model in MODEL_CATALOG)
    assert not any(model.model_id.startswith("localsr_old_video") for model in MODEL_CATALOG)


def test_an_unmeasured_autopilot_table_blocks_a_release_and_a_measured_one_does_not(tmp_path):
    root = _readiness_root(tmp_path / "table", "0123456789abcdef0123456789abcdef01234567")
    table = root / "desktop" / "src-tauri" / "resources" / "autopilot.json"
    table.parent.mkdir(parents=True, exist_ok=True)
    table.write_text(json.dumps({"measured": False}), encoding="utf-8")
    blockers = beta_readiness.hosted_file_blockers(root)
    assert len(blockers) == 1 and blockers[0].startswith("measured-autopilot-table:")
    table.write_text(json.dumps({"measured": True}), encoding="utf-8")
    assert beta_readiness.hosted_file_blockers(root) == []
    # The real tree ships the measured table of the plan search, so the release check takes it.
    assert not any(
        item.startswith("measured-autopilot-table:")
        for item in beta_readiness.hosted_file_blockers(ROOT)
    )


def test_an_unhosted_diagnosis_model_blocks_release_until_its_url_is_filled(tmp_path):
    root = _readiness_root(tmp_path / "diag", "0123456789abcdef0123456789abcdef01234567")
    catalog = root / "src" / "localsr" / "core" / "model_catalog.py"
    base = catalog.read_text(encoding="utf-8")
    catalog.write_text(
        base
        + 'PENDING_DIAGNOSIS_MODEL = CatalogModel(model_id="localsr_diagnosis_v1", download_url="")\n',
        encoding="utf-8",
    )
    blockers = beta_readiness.hosted_file_blockers(root)
    assert len(blockers) == 1 and blockers[0].startswith("hosted-diagnosis-model:")
    catalog.write_text(
        base + 'PENDING_DIAGNOSIS_MODEL = CatalogModel(model_id="localsr_diagnosis_v1", '
        'download_url="https://huggingface.co/HerRei/localsr-models/resolve/0123/x.onnx")\n',
        encoding="utf-8",
    )
    assert beta_readiness.hosted_file_blockers(root) == []
    assert not any(
        item.startswith("hosted-diagnosis-model:")
        for item in beta_readiness.hosted_file_blockers(ROOT)
    )


def test_optional_labs_do_not_block_an_otherwise_ready_release(tmp_path):
    data = json.loads((ROOT / "ci/public-beta-readiness.json").read_text())
    for gate in data["gates"]:
        if gate["blocking"]:
            gate["status"] = "automated-pass"
    data["beta_ready"] = True
    path = tmp_path / "readiness.json"
    path.write_text(json.dumps(data))
    assert beta_readiness.validate(path, ROOT)["beta_ready"]
    optional_lab = next(
        gate for gate in data["gates"] if not gate["blocking"] and gate["status"] == "labs"
    )
    optional_lab["blocking"] = True
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="disagrees"):
        beta_readiness.validate(path, ROOT)


def test_manual_acceptance_requires_evidence(tmp_path):
    data = json.loads((ROOT / "ci/public-beta-readiness.json").read_text())
    data["gates"][0]["status"] = "manual-pass"
    data["gates"][0].pop("evidence", None)
    path = tmp_path / "readiness.json"
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="evidence"):
        beta_readiness.validate(path, ROOT)
    data["gates"][0]["evidence"] = "docs/acceptance/local-run.json"
    path.write_text(json.dumps(data))
    beta_readiness.validate(path, ROOT)


def test_beta_contract_requires_the_update_target_of_every_edition(tmp_path):
    copy_release_metadata(tmp_path)
    public_beta.check(root=tmp_path)
    path = tmp_path / "ci/tauri-release-artifacts.json"
    manifest = json.loads(path.read_text())
    assert {entry["id"]: entry["update_target"] for entry in manifest["artifacts"]} == {
        "macos-arm64-mps": "darwin-aarch64-mps-native",
        "windows-x86_64-cuda": "windows-x86_64-cuda-native",
        "windows-x86_64-cpu": "windows-x86_64-cpu-native",
        "windows-x86_64-directml": "windows-x86_64-directml-native",
        "windows-x86_64-rocm": "windows-x86_64-rocm-native",
        "linux-x86_64-cpu": "linux-x86_64-cpu-native",
        "linux-x86_64-cpu-deb": "linux-x86_64-cpu-deb",
        "linux-x86_64-cuda": "linux-x86_64-cuda-native",
        "linux-x86_64-rocm": "linux-x86_64-rocm-native",
        "linux-x86_64-xpu": "linux-x86_64-xpu-native",
        "linux-x86_64-cuda12-legacy": "linux-x86_64-cuda12-native",
        "windows-x86_64-xpu": "windows-x86_64-xpu-native",
        "macos-x86_64-cpu": "darwin-x86_64-cpu-native",
    }
    del manifest["artifacts"][3]["update_target"]
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="every target"):
        public_beta.check(root=tmp_path)
