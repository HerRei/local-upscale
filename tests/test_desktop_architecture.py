from __future__ import annotations

import importlib.util
import json
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "check_desktop_architecture", ROOT / "scripts" / "check_desktop_architecture.py"
)
assert SPEC and SPEC.loader
architecture = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(architecture)


def test_repository_preserves_the_additive_desktop_boundary() -> None:
    assert architecture.collect_violations(ROOT) == []


def test_package_metadata_must_name_the_app_licence() -> None:
    agpl = {"license": "AGPL-3.0-only"}
    files = {"license-files": ["LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"]}
    assert architecture.licence_violations(agpl, agpl | files, agpl, agpl) == []

    violations = architecture.licence_violations(
        {"license": "MIT"}, {"license": "AGPL-3.0-only", "license-files": ["LICENSE"]}, {}, agpl
    )
    assert any("Cargo" in violation for violation in violations)
    assert any("npm" in violation for violation in violations)
    assert any("LICENSE-EXCEPTIONS" in violation for violation in violations)


def test_rejects_native_authority_inside_the_webview() -> None:
    violations = architecture.webview_authority_violations(
        {
            "dependencies": {
                "@tauri-apps/plugin-shell": "2.0.0",
                "@tauri-apps/plugin-fs": "2.0.0",
            }
        },
        {"permissions": ["core:default", "shell:allow-execute", "fs:allow-home-read"]},
        {
            "desktop/src/unsafe.ts": (
                "import { Command } from '@tauri-apps/plugin-shell';\n"
                "export const models = fetch('https://example.invalid/catalog');\n"
            )
        },
    )

    assert any("native-authority plugins" in violation for violation in violations)
    assert any("filesystem permissions" in violation for violation in violations)
    assert any("direct network access" in violation for violation in violations)
    assert any("Tauri shell API" in violation for violation in violations)


def test_rejects_preview_release_coupling() -> None:
    violations = architecture.workflow_isolation_violations(
        "permissions:\n  contents: write\nsteps:\n  - run: gh release create v1\n",
    )

    assert any("release-write" in violation for violation in violations)
    assert any("publish GitHub releases" in violation for violation in violations)
    assert any("explicit manual build" in violation for violation in violations)


RELEASE_WORKFLOW = """name: Release packages
on:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-22.04
    steps:
      - run: |
          python -m pip check
          python scripts/verify_codec_allowlist.py
          python scripts/smoke_tauri_installer.py
          python scripts/verify_tauri_release_package.py
          python scripts/verify_nvidia_redistributables.py
          python scripts/verify_shipped_binaries.py
          python scripts/build_source_bundle.py
  attach:
    runs-on: ubuntu-24.04
    permissions:
      contents: write
"""


def test_accepts_a_verified_manual_release_workflow() -> None:
    assert architecture.release_package_violations("w.yml", RELEASE_WORKFLOW, {}) == []


def test_rejects_unverified_or_automatic_release_workflows() -> None:
    weakened = (
        RELEASE_WORKFLOW.replace("  workflow_dispatch:", "  workflow_dispatch:\n  push:")
        .replace("permissions:\n  contents: read", "permissions:\n  contents: write")
        .replace("          python scripts/smoke_tauri_installer.py\n", "")
        .replace("python -m pip check", "python build.py --private-preview-media")
    )
    violations = architecture.release_package_violations(
        "w.yml", weakened, {"glibc ceiling": "verify_appimage_libc.py"}
    )

    assert any("must start only by hand" in violation for violation in violations)
    assert any("read-only contents" in violation for violation in violations)
    assert any("only the attach job" in violation for violation in violations)
    assert any("installed package smoke" in violation for violation in violations)
    assert any("consistency check" in violation for violation in violations)
    assert any("glibc ceiling" in violation for violation in violations)
    assert any("private preview media" in violation for violation in violations)


@pytest.mark.parametrize(
    "trigger",
    ["  push:\n", '  "push":\n', "  repository_dispatch:\n", "  pull_request_target:\n"],
)
def test_release_workflows_start_only_by_hand(trigger: str) -> None:
    automatic = RELEASE_WORKFLOW.replace(
        "  workflow_dispatch:\n", "  workflow_dispatch:\n" + trigger
    )
    violations = architecture.release_package_violations("w.yml", automatic, {})

    assert any("must start only by hand" in violation for violation in violations)


def test_only_the_attach_job_may_write_release_contents() -> None:
    moved = RELEASE_WORKFLOW.replace("    permissions:\n      contents: write\n", "").replace(
        "    runs-on: ubuntu-22.04\n",
        "    runs-on: ubuntu-22.04\n    permissions:\n      contents: write\n",
    )
    broad = RELEASE_WORKFLOW.replace(
        "    runs-on: ubuntu-22.04\n", "    runs-on: ubuntu-22.04\n    permissions: write-all\n"
    )
    attach, build = RELEASE_WORKFLOW.split("  attach:\n")
    attach_first = attach.replace(
        "  build:\n", "  attach:\n    runs-on: ubuntu-24.04\n  build:\n"
    ).replace(
        "    runs-on: ubuntu-22.04\n",
        "    runs-on: ubuntu-22.04\n    permissions:\n      contents: write\n",
    )
    for workflow in (moved, broad, attach_first):
        violations = architecture.release_package_violations("w.yml", workflow, {})
        assert any("only the attach job" in violation for violation in violations)


def test_comments_neither_satisfy_nor_trip_a_release_gate() -> None:
    commented = RELEASE_WORKFLOW.replace(
        "          python scripts/smoke_tauri_installer.py\n",
        "          # python scripts/smoke_tauri_installer.py --private-preview-media\n",
    )
    violations = architecture.release_package_violations("w.yml", commented, {})

    assert violations == ["w.yml is missing the installed package smoke"]


def test_rejects_an_unsigned_or_unnotarized_macos_release() -> None:
    script = (ROOT / "scripts" / "release_macos_beta.sh").read_text(encoding="utf-8")
    assert architecture.macos_release_violations(script) == []

    unsigned = script.replace("xcrun notarytool submit", "true").replace(
        "python scripts/sign_macos_keychain.py", "# python scripts/sign_macos_keychain.py"
    )
    violations = architecture.macos_release_violations(unsigned)
    assert any("Developer ID signing" in violation for violation in violations)
    assert any("notarization" in violation for violation in violations)


@pytest.mark.parametrize("name", ["linux-appimages.yml", "windows-installers.yml"])
def test_release_workflows_keep_the_update_identity_and_updater_files(name: str) -> None:
    workflow = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    gates = architecture.RELEASE_PACKAGE_WORKFLOWS[name]
    assert architecture.release_package_violations(name, workflow, gates) == []

    # Without the identity the build has no updater key, so it never checks its feed and
    # shows no switches; without the payload its feed entry cannot change the engine.
    stripped = (
        workflow.replace("release_targets.py --update-env", "release_targets.py")
        .replace("prepare_engine_payload.py", "true")
        .replace("--update-target", "--target")
    )
    violations = architecture.release_package_violations(name, stripped, gates)
    assert any("update build identity" in violation for violation in violations)
    assert any("updater engine payload" in violation for violation in violations)
    assert any("installed update identity" in violation for violation in violations)


def test_the_windows_workflow_uninstalls_copies_updated_from_older_releases() -> None:
    name = "windows-installers.yml"
    workflow = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    gates = architecture.RELEASE_PACKAGE_WORKFLOWS[name]
    stripped = workflow.replace("--update-from", "--from")
    violations = architecture.release_package_violations(name, stripped, gates)
    assert any("uninstall after an update from older releases" in v for v in violations)


def test_the_linux_workflow_keeps_the_debian_package_gates() -> None:
    name = "linux-appimages.yml"
    workflow = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
    gates = architecture.RELEASE_PACKAGE_WORKFLOWS[name]
    # Without its own identity the .deb would try to replace files apt owns; without
    # the apt smoke nothing proves it installs, starts and uninstalls.
    stripped = workflow.replace("verify_deb_dependencies.py", "true").replace(
        "--update-target linux-x86_64-cpu-deb", "--update-target linux-x86_64-cpu"
    )
    violations = architecture.release_package_violations(name, stripped, gates)
    assert any("Debian package dependency check" in violation for violation in violations)
    assert any("Debian package apt smoke" in violation for violation in violations)


def test_rejects_workflows_on_self_hosted_runners(tmp_path: Path) -> None:
    workflows = tmp_path / ".github" / "workflows"
    workflows.mkdir(parents=True)
    (workflows / "hosted.yml").write_text(
        "# was self-hosted\njobs:\n  a:\n    runs-on: macos-latest\n"
    )
    (workflows / "local.yml").write_text("jobs:\n  a:\n    runs-on: [self-hosted, Linux]\n")
    (workflows / "other.yaml").write_text("jobs:\n  a:\n    runs-on: [self-hosted, linux]\n")

    assert architecture.hosted_runner_violations(tmp_path) == [
        ".github/workflows/local.yml targets a self-hosted runner",
        ".github/workflows/other.yaml targets a self-hosted runner",
    ]


def test_release_workflows_install_the_pinned_face_extra() -> None:
    with (ROOT / "pyproject.toml").open("rb") as stream:
        project = tomllib.load(stream)["project"]
    assert "opencv-python-headless==4.10.0.84" in project["dependencies"]
    assert project["optional-dependencies"]["face"] == []

    for workflow_name in ("linux-appimages.yml", "windows-installers.yml", "tauri-preview.yml"):
        workflow = (ROOT / ".github/workflows" / workflow_name).read_text()
        assert ".[package,video,face]" in workflow or "backend_wheelhouse.py" in workflow


def test_desktop_catalog_fails_closed_for_unresolved_checkpoint_rights() -> None:
    manifest = json.loads(
        (ROOT / "desktop/src-tauri/resources/model-catalog.json").read_text(encoding="utf-8")
    )
    models = {model["model_id"]: model for model in manifest["models"]}

    assert "hat_s_x4_face" not in models and "hat_l_x4_face" not in models
    assert all(
        model["automated_download_allowed"]
        for model in models.values()
        if model.get("availability", "available") == "available"
    )
    assert all(
        not model["automated_download_allowed"]
        for model in models.values()
        if model.get("availability") == "coming_soon"
    )
    assert all(model["commercial_use_allowed"] is not None for model in models.values())
    assert all(not model["pair_with"] for model in models.values())

    for model_id in ("realplksr_hfa2k_anime_x4", "realplksr_nomoswebphoto_x4"):
        assert models[model_id]["automated_download_allowed"] is True
        assert models[model_id]["terms_acceptance_required"] is False
        assert models[model_id]["commercial_use_allowed"] is True
        assert models[model_id]["license_name"] == "CC BY 4.0"
        assert models[model_id]["attribution_required"] is True
        assert models[model_id]["redistribution_allowed"] is True
    # The Best preset's model is supported; the anime model stays Labs (#97, #122).
    assert models["realplksr_nomoswebphoto_x4"]["support_tier"] == "supported"
    assert models["realplksr_hfa2k_anime_x4"]["support_tier"] == "labs"


def test_tauri_preview_keeps_cargo_output_in_the_ephemeral_workspace() -> None:
    workflow = (ROOT / ".github" / "workflows" / "tauri-preview.yml").read_text()

    assert "CARGO_TARGET_DIR: ${{ github.workspace }}/desktop/src-tauri/target" in workflow
    assert "/mnt/hdd" not in workflow
    assert "CARGO_CACHE" not in workflow


def test_hosted_pr_workflows_run_in_parallel_on_fresh_runners() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    preview = (ROOT / ".github" / "workflows" / "tauri-preview.yml").read_text()

    # CI and Preview may cancel only older runs of themselves.
    assert "group: localsr-ci-${{ github.ref }}" in ci
    assert "group: localsr-tauri-${{ github.ref }}" in preview
    for workflow in (ci, preview):
        assert "self-hosted" not in workflow
        assert "--system-site-packages" not in workflow

    assert "needs:" not in ci
    assert ci.count("runs-on: ubuntu-24.04") == 5
    assert "runs-on: windows-2022" in ci
    assert "runs-on: macos-latest" in ci
    assert preview.count("needs:") == 1
    assert "needs: verify" in preview
    assert "max-parallel:" not in preview
    assert preview.count("runner: '[\"ubuntu-24.04\"]'") == 2
    assert preview.count("runner: '[\"windows-2022\"]'") == 2
    assert "runner: '[\"macos-latest\"]'" in preview


def test_hosted_lint_checks_workflows_in_the_checkout() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    assert "rsync" not in ci
    assert "-config-file .github/actionlint.yaml" in ci
    assert ".github/workflows/*.yml" in ci


def test_ci_visual_job_uses_pinned_playwright_container_matching_package_json() -> None:
    ci = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
    package = json.loads((ROOT / "desktop" / "package.json").read_text(encoding="utf-8"))
    pw_version = package["devDependencies"]["@playwright/test"]
    visual = ci.split("  e2e-visual:\n", 1)[1]
    assert f"image: mcr.microsoft.com/playwright:v{pw_version}-noble" in visual
    assert "npx playwright test --grep @visual" in visual


def test_rust_and_npm_forbidden_plugin_names_cover_both_ecosystems() -> None:
    assert "@tauri-apps/plugin-shell" in architecture.FORBIDDEN_WEBVIEW_PACKAGES
    assert "tauri-plugin-shell" in architecture.FORBIDDEN_TAURI_PLUGINS
    assert architecture.FORBIDDEN_WEBVIEW_PACKAGES.isdisjoint(architecture.FORBIDDEN_TAURI_PLUGINS)


def test_rejects_attach_without_success_or_upload_before_upgrade_verification() -> None:
    gated_workflow = RELEASE_WORKFLOW.replace(
        "          python scripts/build_source_bundle.py\n",
        "          python scripts/build_source_bundle.py\n"
        "      - name: Update from older releases\n"
        "        run: python scripts/upgrade_check.py\n"
        "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9\n"
        "        with:\n"
        "          name: pkg\n"
        "          path: out/*\n"
        "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9\n"
        "        if: failure()\n"
        "        with:\n"
        "          name: logs\n"
        "          path: logs/*\n",
    ).replace(
        "  attach:\n",
        "  attach:\n    needs: build\n    if: ${{ success() && inputs.release_tag != '' }}\n",
    )
    gates = {"update from older releases": "upgrade_check.py"}
    assert architecture.release_package_violations("w.yml", gated_workflow, gates) == []

    cancelled_only = gated_workflow.replace(
        "if: ${{ success() && inputs.release_tag != '' }}",
        "if: ${{ !cancelled() }}",
    )
    cancelled_with_tag = gated_workflow.replace(
        "if: ${{ success() && inputs.release_tag != '' }}",
        "if: ${{ !cancelled() && inputs.release_tag != '' }}",
    )
    for bad_attach in (cancelled_only, cancelled_with_tag):
        violations = architecture.release_package_violations("w.yml", bad_attach, gates)
        assert any("success()" in violation for violation in violations)

    upload_before_upgrade = gated_workflow.replace(
        "      - name: Update from older releases\n"
        "        run: python scripts/upgrade_check.py\n"
        "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9\n"
        "        with:\n"
        "          name: pkg\n"
        "          path: out/*\n",
        "      - uses: actions/upload-artifact@cf430e030ddbb5b0abf93d22962f4752f3646cd9\n"
        "        with:\n"
        "          name: pkg\n"
        "          path: out/*\n"
        "      - name: Update from older releases\n"
        "        run: python scripts/upgrade_check.py\n",
    )
    violations = architecture.release_package_violations("w.yml", upload_before_upgrade, gates)
    assert any("uploads artifacts before" in violation for violation in violations)


@pytest.mark.parametrize(
    "condition",
    [
        "success() || inputs.release_tag != ''",
        "inputs.release_tag != '' || success()",
        "success() && inputs.release_tag != '' || true",
        "success() == false",
        "!(success() && inputs.release_tag != '')",
    ],
)
def test_rejects_optional_release_attach_success(condition: str) -> None:
    workflow = RELEASE_WORKFLOW.replace(
        "  attach:\n", f"  attach:\n    needs: build\n    if: ${{{{ {condition} }}}}\n"
    )
    violations = architecture.release_package_violations("w.yml", workflow, {})
    assert any("success()" in violation for violation in violations)


def test_allows_attach_labs_write_permission_and_forbids_a_attach_depending_on_labs() -> None:
    with_labs = (
        RELEASE_WORKFLOW
        + """  build-labs:
    runs-on: ubuntu-22.04
    continue-on-error: true
    steps:
      - run: echo ok
  attach-labs:
    needs: build-labs
    if: ${{ success() && inputs.release_tag != '' }}
    runs-on: ubuntu-24.04
    permissions:
      contents: write
"""
    )
    assert architecture.release_package_violations("w.yml", with_labs, {}) == []

    coupled = with_labs.replace(
        "  attach:\n",
        "  attach:\n    needs: [build, build-labs]\n    if: ${{ success() && inputs.release_tag != '' }}\n",
    )
    violations = architecture.release_package_violations("w.yml", coupled, {})
    assert any("labs" in v.lower() for v in violations)

    bypass_labs = with_labs.replace(
        "if: ${{ success() && inputs.release_tag != '' }}",
        "if: ${{ always() && inputs.release_tag != '' }}",
    )
    violations = architecture.release_package_violations("w.yml", bypass_labs, {})
    assert any("success()" in v for v in violations)
