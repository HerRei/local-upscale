#!/usr/bin/env python3
"""Enforce the LocalSR desktop architecture and CI boundary.

The webview delegates native authority to Rust and inference to the Python
worker. Release packages are built by hand on GitHub-hosted runners or the Mac:
the Linux and Windows workflows verify every package before attaching it, and
the Mac release is signed and notarized.
"""

from __future__ import annotations

import argparse
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
APP_LICENCE = "AGPL-3.0-only"
APP_LICENCE_FILES = ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md")

RELEASE_PACKAGE_GATES = {
    "installed package smoke": "smoke_tauri_installer.py",
    "package architecture check": "verify_tauri_release_package.py",
    "codec allowlist": "verify_codec_allowlist.py",
    "NVIDIA redistribution policy": "verify_nvidia_redistributables.py",
    "shipped binaries licence gate": "verify_shipped_binaries.py",
    "release environment consistency check": "python -m pip check",
    "corresponding source bundle": "build_source_bundle.py",
}
# Every direct edition updates itself: its host carries the updater key and feed target,
# the installed smoke proves it, and its engine package goes with the updater files.
UPDATE_GATES = {
    "update build identity": "release_targets.py --update-env",
    "installed update identity": "--update-target",
    "updater engine payload": "prepare_engine_payload.py",
    "engine chunk store": "engine-chunks",
    # Older releases' own updaters must take this release (the 0.5.2 incident).
    "update from older releases": "upgrade_check.py",
}
# The CPU .deb: its own identity (apt installs its updates), its Depends, and an install,
# start and removal with apt.
DEBIAN_PACKAGE_GATES = {
    "Debian package build": "--bundles deb",
    "Debian package update identity": "--update-env linux-x86_64-cpu-deb",
    "Debian package dependency check": "verify_deb_dependencies.py",
    "Debian package apt smoke": "--update-target linux-x86_64-cpu-deb",
}
RELEASE_PACKAGE_WORKFLOWS = {
    "linux-appimages.yml": {
        "glibc ceiling": "verify_appimage_libc.py",
        "host libraries stay out of the bundle": "verify_appimage_host_libraries.py",
        "offline window check": "verify_appimage_window.py",
        **UPDATE_GATES,
        **DEBIAN_PACKAGE_GATES,
    },
    "windows-installers.yml": {
        **UPDATE_GATES,
        # An updated copy must still uninstall, leaving only the user's files (0.7.0).
        "uninstall after an update from older releases": "--update-from",
    },
}
MACOS_RELEASE_GATES = {
    "Developer ID signing": "sign_macos_keychain.py",
    "notarization": "xcrun notarytool submit",
    "stapled tickets": "xcrun stapler staple",
    "Gatekeeper assessment": "spctl --assess",
    "codec allowlist": "verify_codec_allowlist.py",
    "shipped binaries licence gate": "verify_shipped_binaries.py",
    "minimum macOS of native files": "verify_macos_deployment.py",
    "worker smoke": "packaging/smoke_worker.py",
    "host smoke": "--headless-smoke-test",
    "signed update archive": "beta_update_signing.py sign",
    "signed release statement": "beta_update_signing.py statement",
    "engine chunk store": "engine-chunks",
    "macOS app bundle chunk store": "build-app",
    "macOS app bundle chunk verification": "verify-app",
    "update from older releases": "upgrade_check.py",
    "corresponding source bundle": "build_source_bundle.py",
}

FORBIDDEN_WEBVIEW_PACKAGES = {
    "@tauri-apps/plugin-fs",
    "@tauri-apps/plugin-http",
    "@tauri-apps/plugin-process",
    "@tauri-apps/plugin-shell",
}
FORBIDDEN_TAURI_PLUGINS = {
    "tauri-plugin-fs",
    "tauri-plugin-http",
    "tauri-plugin-process",
    "tauri-plugin-shell",
}
FORBIDDEN_WEBVIEW_PERMISSIONS = ("fs:", "http:", "process:", "shell:")
FORBIDDEN_FRONTEND_PATTERNS = {
    "direct network access": re.compile(r"\bfetch\s*\("),
    "Node child processes": re.compile(r"(?:node:)?child_process"),
    "Tauri filesystem API": re.compile(r"@tauri-apps/(?:api/fs|plugin-fs)"),
    "Tauri HTTP API": re.compile(r"@tauri-apps/(?:api/http|plugin-http)"),
    "Tauri process API": re.compile(r"@tauri-apps/(?:api/process|plugin-process)"),
    "Tauri shell API": re.compile(r"@tauri-apps/(?:api/shell|plugin-shell)"),
}


def _read(root: Path, relative: str) -> str:
    path = root / relative
    try:
        return path.read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(
            f"required architecture file is unavailable: {relative}: {error}"
        ) from error


def _load_json(root: Path, relative: str) -> dict[str, object]:
    try:
        value = json.loads(_read(root, relative))
    except json.JSONDecodeError as error:
        raise ValueError(f"invalid JSON in {relative}: {error}") from error
    if not isinstance(value, dict):
        raise ValueError(f"{relative} must contain a JSON object")
    return value


def _load_toml(root: Path, relative: str) -> dict[str, object]:
    try:
        return tomllib.loads(_read(root, relative))
    except tomllib.TOMLDecodeError as error:
        raise ValueError(f"invalid TOML in {relative}: {error}") from error


def webview_authority_violations(
    package: dict[str, object],
    capability: dict[str, object],
    sources: dict[str, str],
) -> list[str]:
    """Return violations that would move native authority into JavaScript."""

    violations: list[str] = []
    dependencies = package.get("dependencies", {})
    if not isinstance(dependencies, dict):
        violations.append("desktop/package.json dependencies must be an object")
        dependencies = {}
    installed_forbidden = sorted(FORBIDDEN_WEBVIEW_PACKAGES.intersection(dependencies))
    if installed_forbidden:
        violations.append(
            "the webview must not install native-authority plugins: "
            + ", ".join(installed_forbidden)
        )

    permissions = capability.get("permissions", [])
    if not isinstance(permissions, list) or not all(
        isinstance(permission, str) for permission in permissions
    ):
        violations.append("desktop capabilities must contain a string permission list")
        permissions = []
    forbidden_permissions = sorted(
        permission
        for permission in permissions
        if permission.startswith(FORBIDDEN_WEBVIEW_PERMISSIONS)
    )
    if forbidden_permissions:
        violations.append(
            "the webview must not receive shell, process, HTTP, or filesystem permissions: "
            + ", ".join(forbidden_permissions)
        )

    for relative, contents in sorted(sources.items()):
        for label, pattern in FORBIDDEN_FRONTEND_PATTERNS.items():
            if pattern.search(contents):
                violations.append(f"{relative} contains forbidden {label}")
    return violations


def workflow_isolation_violations(preview: str) -> list[str]:
    """Return violations that couple preview packaging to public releases."""

    violations: list[str] = []
    preview = _code(preview)
    preview_lower = preview.lower()
    if "contents: write" in preview_lower:
        violations.append("the preview workflow must not have release-write permission")
    if re.search(r"\bgh\s+release\b", preview, flags=re.IGNORECASE):
        violations.append("the preview workflow must not publish GitHub releases")
    if re.search(r"(?m)^\s{6,}tags:\s*$", preview):
        violations.append("the preview workflow must not run as a tag release pipeline")
    if "github.event_name == 'workflow_dispatch' && inputs.build_packages" not in preview:
        violations.append("preview installers must remain an explicit manual build")
    if "retention-days: 7" not in preview:
        violations.append("private preview artifacts must retain the seven-day limit")
    return violations


def _code(text: str) -> str:
    """The text without comment lines, so a comment can neither satisfy nor trip a check."""

    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _workflow_jobs(code: str) -> dict[str, str]:
    jobs_match = re.search(r"(?ms)^jobs:\n(.*)\Z", code)
    if jobs_match is None:
        return {}
    body = jobs_match.group(1)
    starts = list(re.finditer(r"(?m)^  ([\w-]+):\s*$", body))
    jobs: dict[str, str] = {}
    for index, match in enumerate(starts):
        end = starts[index + 1].start() if index + 1 < len(starts) else len(body)
        jobs[match.group(1)] = body[match.end() : end]
    return jobs


def _job_steps(job_body: str) -> list[str]:
    steps_match = re.search(r"(?ms)^    steps:\s*\n(.*?)(?=^    \S|\Z)", job_body)
    if steps_match is None:
        return []
    section = steps_match.group(1)
    first_item = re.search(r"(?m)^( +)- ", section)
    if first_item is None:
        return []
    indent = first_item.group(1)
    starts = list(re.finditer(rf"(?m)^{re.escape(indent)}- ", section))
    return [
        section[
            match.start() : starts[index + 1].start() if index + 1 < len(starts) else len(section)
        ]
        for index, match in enumerate(starts)
    ]


def _is_upload_artifact_step(step: str) -> bool:
    return bool(re.search(r"(?m)^\s*(?:-\s+)?uses:\s*actions/upload-artifact@", step))


def _is_failure_only_step(step: str) -> bool:
    return bool(
        re.search(r"(?m)^\s*(?:-\s+)?if:\s*(?:\$\{\{\s*)?failure\(\s*\)(?:\s*\}\})?\s*$", step)
    )


def release_package_violations(name: str, workflow: str, gates: dict[str, str]) -> list[str]:
    """Return violations that could attach an unverified Linux or Windows package."""

    violations: list[str] = []
    code = _code(workflow)
    trigger_block = re.search(r"(?m)^on:\n((?:[ \t].*\n|\n)*)", code + "\n")
    triggers = set(
        re.findall(
            r"(?m)^  [\"']?([\w-]+)[\"']?\s*:", trigger_block.group(1) if trigger_block else ""
        )
    )
    if triggers != {"workflow_dispatch"}:
        violations.append(f"{name} must start only by hand, not on {sorted(triggers)}")
    if not re.search(r"(?m)^permissions:\n  contents: read$", code):
        violations.append(f"{name} must default to read-only contents")
    jobs = _workflow_jobs(code)
    attach_job = jobs.get("attach")
    attach_labs_job = jobs.get("attach-labs")
    write_jobs = [job_name for job_name, body in jobs.items() if "contents: write" in body]
    allowed_write_jobs = {"attach", "attach-labs"}
    expected_write_count = len(write_jobs)
    if (
        "write-all" in code
        or attach_job is None
        or "attach" not in write_jobs
        or not set(write_jobs).issubset(allowed_write_jobs)
        or code.count("contents: write") != expected_write_count
    ):
        violations.append(f"only the attach job of {name} may write release contents")
    if attach_job is not None:
        needs_match = re.search(r"(?m)^    needs:\s*(.+)$", attach_job)
        if needs_match is not None and re.search(r"[\w-]*-labs\b", needs_match.group(1)):
            violations.append(f"{name} attach job must not depend on Labs (B-tier) jobs")
    for attach_name, body in (("attach", attach_job), ("attach-labs", attach_labs_job)):
        if body is None:
            continue
        attach_if = re.search(r"(?m)^    if:\s*(.+)$", body)
        if attach_if is not None:
            condition = attach_if.group(1).strip().removeprefix("${{").removesuffix("}}").strip()
            # Require success() itself as a conjunct in a simple attach condition.
            has_required_success = bool(
                re.search(r"(?:^|&&\s*)success\(\s*\)(?:\s*&&|$)", condition)
            )
            has_bypass = bool(
                re.search(r"(?i)\|\||(?:!\s*success|cancelled|always|failure)\s*\(", condition)
            )
            if not has_required_success or has_bypass:
                violations.append(
                    f"{name} {attach_name} job must require success() rather than bypassing prerequisites"
                )
    all_gates = RELEASE_PACKAGE_GATES | gates
    for label, token in all_gates.items():
        if token not in code:
            violations.append(f"{name} is missing the {label}")
    for job_name, job_body in jobs.items():
        if job_name in {"attach", "attach-labs"}:
            continue
        steps = _job_steps(job_body)
        first_release_upload = next(
            (
                index
                for index, step in enumerate(steps)
                if _is_upload_artifact_step(step) and not _is_failure_only_step(step)
            ),
            None,
        )
        if first_release_upload is None:
            continue
        post_upload_non_uploads = [
            step for step in steps[first_release_upload + 1 :] if not _is_upload_artifact_step(step)
        ]
        if not post_upload_non_uploads:
            continue
        post_upload_text = "\n".join(post_upload_non_uploads)
        matched_gate = False
        for label, token in all_gates.items():
            if token in post_upload_text:
                violations.append(f"{name} uploads artifacts before the {label}")
                matched_gate = True
        if not matched_gate:
            violations.append(f"{name} uploads artifacts before remaining steps in job {job_name}")
    if "--private-preview-media" in code:
        violations.append(f"{name} must not package the private preview media runtime")
    return violations


def macos_release_violations(script: str) -> list[str]:
    """Return violations that could publish an unsigned or unnotarized Mac release."""

    code = _code(script)
    return [
        f"the macOS release script is missing the {label}"
        for label, token in MACOS_RELEASE_GATES.items()
        if token not in code
    ]


def hosted_runner_violations(root: Path) -> list[str]:
    """Every workflow runs on GitHub-hosted runners; the self-hosted ones are retired."""

    return [
        f"{path.relative_to(root).as_posix()} targets a self-hosted runner"
        for path in sorted((root / ".github" / "workflows").glob("*.y*ml"))
        if "self-hosted" in _code(path.read_text(encoding="utf-8"))
    ]


def licence_violations(
    cargo_package: dict, python_project: dict, npm_package: dict, tauri_bundle: dict
) -> list[str]:
    """The app's own licence, named the same way in every manifest (LICENSE-EXCEPTIONS
    holds its section 7 terms; mobile/ and integrations/ have their own MIT files)."""

    violations = [
        f"the {name} manifest must name the app licence {APP_LICENCE}"
        for name, metadata in (
            ("Cargo", cargo_package),
            ("Python", python_project),
            ("npm", npm_package),
            ("Tauri bundle", tauri_bundle),
        )
        if metadata.get("license") != APP_LICENCE
    ]
    missing = [
        name for name in APP_LICENCE_FILES if name not in python_project.get("license-files", [])
    ]
    if missing:
        violations.append("the Python package must carry " + ", ".join(missing))
    return violations


def collect_violations(root: Path = ROOT) -> list[str]:
    """Validate the complete checked-in migration boundary."""

    violations: list[str] = []
    package = _load_json(root, "desktop/package.json")
    tauri = _load_json(root, "desktop/src-tauri/tauri.conf.json")
    capability = _load_json(root, "desktop/src-tauri/capabilities/default.json")
    cargo = _load_toml(root, "desktop/src-tauri/Cargo.toml")
    pyproject = _load_toml(root, "pyproject.toml")

    npm_version = package.get("version")
    tauri_version = tauri.get("version")
    cargo_package = cargo.get("package", {})
    python_project = pyproject.get("project", {})
    if not isinstance(cargo_package, dict) or not isinstance(python_project, dict):
        violations.append("Cargo and Python project metadata must be tables")
    else:
        versions = {
            str(npm_version),
            str(tauri_version),
            str(cargo_package.get("version")),
            str(python_project.get("version")),
        }
        if len(versions) != 1:
            violations.append("Python, npm, Cargo, and Tauri versions must remain synchronized")
        violations.extend(
            licence_violations(cargo_package, python_project, package, tauri.get("bundle") or {})
        )

    if package.get("private") is not True:
        violations.append("the desktop npm package must remain private and unpublished")
    if tauri.get("identifier") != "com.localsr.desktop.next":
        violations.append("the additive desktop must keep bundle id com.localsr.desktop.next")

    cargo_dependencies = cargo.get("dependencies", {})
    if isinstance(cargo_dependencies, dict):
        forbidden_rust_plugins = sorted(FORBIDDEN_TAURI_PLUGINS.intersection(cargo_dependencies))
        if forbidden_rust_plugins:
            violations.append(
                "the Tauri host must not register broad webview plugins: "
                + ", ".join(forbidden_rust_plugins)
            )

    frontend_sources = {
        str(path.relative_to(root)): path.read_text(encoding="utf-8")
        for path in sorted((root / "desktop" / "src").rglob("*"))
        if path.suffix in {".svelte", ".ts"} and not path.name.endswith(".test.ts")
    }
    violations.extend(webview_authority_violations(package, capability, frontend_sources))

    preview = _read(root, ".github/workflows/tauri-preview.yml")
    violations.extend(workflow_isolation_violations(preview))
    for name, gates in RELEASE_PACKAGE_WORKFLOWS.items():
        workflow = _read(root, f".github/workflows/{name}")
        violations.extend(release_package_violations(name, workflow, gates))
    violations.extend(macos_release_violations(_read(root, "scripts/release_macos_beta.sh")))
    violations.extend(hosted_runner_violations(root))

    build_script = _read(root, "scripts/build_tauri_preview.py")
    if 'BUILD_ROOT = ROOT / "build" / "tauri-preview"' not in build_script:
        violations.append("preview build output must stay below build/tauri-preview")
    if 'packaging" / "tauri_worker.spec"' not in build_script:
        violations.append("preview packaging must use the worker-only PyInstaller specification")

    worker_spec = _read(root, "packaging/tauri_worker.spec")
    if '"PySide6"' not in worker_spec:
        violations.append('worker package must continue to exclude "PySide6"')

    paths = _read(root, "desktop/src-tauri/src/paths.rs")
    if 'shared_root.join("next")' not in paths:
        violations.append("preview state must remain below the separate LocalSR/next root")
    if 'shared_root.join("models")' not in paths:
        violations.append("only the verified LocalSR/models cache may be shared")

    return violations


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args()
    try:
        violations = collect_violations(args.root.resolve())
    except ValueError as error:
        print(f"Desktop architecture check failed:\n- {error}")
        return 1
    if violations:
        print("Desktop architecture check failed:")
        for violation in violations:
            print(f"- {violation}")
        return 1
    print(
        "Desktop architecture boundary valid: isolated webview, Rust authority, "
        "Python worker, and verified release builds."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
