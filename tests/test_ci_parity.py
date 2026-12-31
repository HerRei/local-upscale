"""CI parity between the release legs (platform audit 24 Dec: PA-34, PA-35, PA-36).

Each leg runs the checks the others run: the DirectML probe without its skip, the
standard-user install, the older-release upgrade check, the AppImage metadata of the Labs
AppImages, a user FFmpeg for the Windows tests, and a real WebView2 run of the app.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / ".github" / "workflows"


def _workflow(name: str) -> dict:
    return yaml.safe_load((WORKFLOWS / name).read_text(encoding="utf-8"))


def _on(workflow: dict) -> dict:
    # PyYAML reads the bare key `on` as True.
    return workflow.get("on", workflow.get(True))


def _step(steps: list[dict], name: str) -> dict:
    matches = [step for step in steps if step.get("name") == name]
    assert len(matches) == 1, f"expected one step named {name!r}, found {len(matches)}"
    return matches[0]


WINDOWS_LEGS = ("CPU", "DirectML", "CUDA")


def _runs_on_leg(condition: str | None, backend: str) -> bool:
    """Whether a step `if:` made only of `matrix.backend == '<X>'` terms selects `backend`."""
    if condition is None:
        return True
    text = condition.replace("${{", "").replace("}}", "")
    legs = {leg for leg in (*WINDOWS_LEGS, "AMD-ROCm") if f"matrix.backend == '{leg}'" in text}
    assert legs, f"unexpected step condition: {condition!r}"
    return backend in legs


def test_the_directml_leg_probes_its_adapters_in_the_installed_package_smoke():
    steps = _workflow("windows-installers.yml")["jobs"]["installer"]["steps"]
    build = _step(steps, "Build, verify and smoke-test the installer")["run"]
    assert "LOCALSR_SKIP_DIRECTML_PROBE" not in build
    # The probe still runs under the smoke test's own timeout.
    assert "smoke_tauri_installer.py --backend" in build and "--timeout 1800" in build


@pytest.mark.parametrize("backend", WINDOWS_LEGS)
def test_every_windows_leg_installs_as_a_standard_user(backend):
    steps = _workflow("windows-installers.yml")["jobs"]["installer"]["steps"]
    step = _step(steps, "Install as a standard user without administrator rights")
    assert _runs_on_leg(step.get("if"), backend)
    assert "New-LocalUser" in step["run"]


def test_the_windows_cpu_leg_runs_the_older_release_upgrade_check():
    steps = _workflow("windows-installers.yml")["jobs"]["installer"]["steps"]
    for name in (
        "Compute older-release upgrade probe cache key",
        "Restore compiled older-release upgrade probes",
    ):
        step = _step(steps, name)
        assert _runs_on_leg(step.get("if"), "CPU"), name
        assert _runs_on_leg(step.get("if"), "CUDA"), name
    save = _step(steps, "Save compiled older-release upgrade probes")["if"]
    assert "matrix.backend == 'CPU'" in save and "matrix.backend == 'CUDA'" in save
    check = _step(steps, "Update from older releases with their own update code")["run"]
    upgrade, installers = check.split('if ("${{ matrix.backend }}" -ne "CUDA")')
    assert 'if ("${{ matrix.backend }}" -ne "DirectML")' in upgrade
    assert "scripts/upgrade_check.py" in upgrade
    # CPU and DirectML still install over published installers; the newest older release
    # comes from the same list, not from a tag written into the workflow.
    assert "upgrade_check.older_releases_for(" in installers
    assert "--update-from $installers[$latest]" in installers


def test_the_windows_cpu_leg_checks_every_older_release_and_cuda_the_oldest_and_newest():
    import re
    import subprocess
    import sys

    steps = _workflow("windows-installers.yml")["jobs"]["installer"]["steps"]
    run = _step(steps, "Update from older releases with their own update code")["run"]
    # Without --from, upgrade_check.py takes every older release: only CUDA passes tags.
    start = run.index('if ("${{ matrix.backend }}" -eq "CUDA") {')
    assert run.index("$fromArgs = @()") < start
    branch = run[start : run.index("Get-PSDrive", start)]
    assert '$fromArgs = @("--from", $ends[0], "--from", $ends[1])' in branch
    assert run.count("--from") == branch.count("--from") == 2
    command = run[run.index("python scripts/upgrade_check.py") : run.index("$code =")]
    assert command.rstrip().endswith("@fromArgs")
    picker = re.search(r'python -c "([^"]+)"', branch).group(1)
    picker = picker.replace("${{ matrix.id }}", "windows-x86_64-cuda")
    out = subprocess.run(
        [sys.executable, "-c", picker], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    sys.path.insert(0, str(ROOT / "scripts"))
    import upgrade_check

    # upgrade_check.py skips a tag that is not older than the version being built, and
    # OLDER_RELEASES ends with that version until the next bump: it must not be picked.
    building = upgrade_check.version()
    every = upgrade_check.older_releases_for("windows-x86_64-cuda")
    older = [tag for tag in every if upgrade_check._older(tag, building)]
    assert out == [older[0], older[-1]] and len(older) > 2


@pytest.mark.parametrize("backend", ["CPU", "AMD-ROCm"])
def test_the_linux_rocm_leg_runs_the_older_release_upgrade_steps(backend):
    steps = _workflow("linux-appimages.yml")["jobs"]["appimage"]["steps"]
    for name in (
        "Compute older-release upgrade probe cache key",
        "Restore compiled older-release upgrade probes",
        "Update from older releases with their own update code",
    ):
        assert _runs_on_leg(_step(steps, name).get("if"), backend), name
    save = _step(steps, "Save compiled older-release upgrade probes")["if"]
    assert f"matrix.backend == '{backend}'" in save
    check = _step(steps, "Update from older releases with their own update code")
    assert "scripts/upgrade_check.py" in check["run"]
    # Progress shows while the check runs, not in one block when it ends.
    assert check["env"]["PYTHONUNBUFFERED"] == "1"


def test_the_cpu_leg_checks_every_older_release_and_rocm_the_oldest_and_newest():
    import re
    import subprocess
    import sys

    steps = _workflow("linux-appimages.yml")["jobs"]["appimage"]["steps"]
    run = _step(steps, "Update from older releases with their own update code")["run"]
    branch = run[run.index('if [ "${{ matrix.backend }}" = "AMD-ROCm" ]') : run.index("fi\n")]
    assert 'from=(--from "${ends[0]}" --from "${ends[1]}")' in branch
    assert run.rstrip().endswith('"${from[@]}"')
    assert run.index("from=()") < run.index("if [")
    picker = re.search(r'python -c "([^"]+)"', branch).group(1)
    picker = picker.replace("${{ matrix.id }}", "linux-x86_64-rocm")
    out = subprocess.run(
        [sys.executable, "-c", picker], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    sys.path.insert(0, str(ROOT / "scripts"))
    import upgrade_check

    # As on Windows CUDA: never the version being built, which the check would skip.
    building = upgrade_check.version()
    every = upgrade_check.older_releases_for("linux-x86_64-rocm")
    older = [tag for tag in every if upgrade_check._older(tag, building)]
    assert out == [older[0], older[-1]] and len(older) > 2


def test_the_rocm_upgrade_check_has_room_and_keeps_the_packages():
    steps = _workflow("linux-appimages.yml")["jobs"]["appimage"]["steps"]
    names = [step.get("name") for step in steps]
    room = _step(steps, "Make room for the ROCm upgrade check")
    assert room["if"] == "matrix.backend == 'AMD-ROCm'"
    assert names.index("Make room for the ROCm upgrade check") < names.index(
        "Update from older releases with their own update code"
    )
    lines = room["run"][room["run"].index("rm -rf") :].splitlines()
    command = []
    for line in lines:
        command.append(line)
        if not line.rstrip().endswith("\\"):
            break
    removed = " ".join(command)
    assert "/mnt/lsr/build/*" in removed
    for kept in ("/mnt/lsr/out", "/mnt/lsr/venv", "/mnt/lsr/apt-source-cache", "probe-cache"):
        assert kept not in removed, kept


def test_the_labs_appimages_carry_the_tier_a_metadata():
    steps = _workflow("linux-appimages.yml")["jobs"]["appimage-labs"]["steps"]
    build = _step(steps, "Build, verify and smoke-test the Labs AppImage")["run"]
    for key in (
        "X-AppImage-Homepage",
        "X-AppImage-Name",
        "X-AppImage-Version",
        "X-AppImage-Arch",
        "X-AppImage-UpdateURL",
    ):
        assert key in build, key
    assert 'test -z "$("$ARTIFACT" --appimage-updateinformation)"' in build


def test_test_windows_installs_the_pinned_ffmpeg_and_refuses_ffmpeg_skips():
    steps = _workflow("ci.yml")["jobs"]["test-windows"]["steps"]
    names = [step.get("name") for step in steps]
    install = _step(steps, "Install the pinned FFmpeg for the user-FFmpeg tests")
    # The full build (libsvtav1 for the HDR fixtures), and the real binaries ahead of
    # Chocolatey's shims, which a cancel would stop without stopping FFmpeg.
    assert "choco install ffmpeg-full --version=9.0.1" in install["run"]
    assert "GITHUB_PATH" in install["run"]
    assert names.index(install["name"]) < names.index("Run the Python test suite")
    run = _step(steps, "Run the Python test suite")["run"]
    assert "--junitxml" in run and "user-installed ffmpeg" in run


def test_the_windows_real_webview_run_is_nightly_and_on_release_tags_not_per_pr():
    workflow = _workflow("windows-realapp.yml")
    on = _on(workflow)
    assert "pull_request" not in on and "push" in on
    assert set(on["push"]) == {"tags"}
    assert on["push"]["tags"] == ["v*"]
    assert on["schedule"] and "workflow_call" in on and "workflow_dispatch" in on
    job = workflow["jobs"]["windows-realapp"]
    assert job["runs-on"].startswith("windows-")
    smoke = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "cargo install tauri-driver" in smoke
    assert "desktop/realapp/smoke.mjs --portable" in smoke
    assert "--native-driver" in smoke
    assert "--features tauri/custom-protocol,devdiag" in smoke.replace('"', "")
    # A nightly run checks out the release branch, not the default branch.
    plan = "\n".join(str(step.get("run", "")) for step in workflow["jobs"]["plan"]["steps"])
    assert "release/v" in plan and "LOCALSR_NIGHTLY_REF" in plan
    # The worker is frozen from PyPI's PyAV (x264/x265) under the private-build opt-out, so
    # nothing built here may leave the runner.
    freeze = _step(job["steps"], "Install the CPU Python environment and freeze the worker")
    assert freeze["env"]["LOCALSR_PRIVATE_PREVIEW_MEDIA"] == "1"
    uses = [
        str(step.get("uses", "")) for steps in workflow["jobs"].values() for step in steps["steps"]
    ]
    assert not any("upload-artifact" in use for use in uses)


def test_platform_acceptance_can_start_the_windows_real_webview_run_on_a_branch():
    workflow = _workflow("platform-acceptance.yml")
    assert "windows_realapp" in _on(workflow)["workflow_dispatch"]["inputs"]
    job = workflow["jobs"]["windows-realapp"]
    assert job["uses"] == "./.github/workflows/windows-realapp.yml"
    assert job["if"] == "${{ inputs.windows_realapp }}"
    for other in ("windows", "linux-realapp"):
        assert "!inputs.windows_realapp" in workflow["jobs"][other]["if"]
    # The Linux real-app worker is frozen from PyPI's PyAV too, under the same opt-out, so
    # nothing built in this workflow may leave the runner.
    linux = workflow["jobs"]["linux-realapp"]["steps"]
    freeze = _step(linux, "Install CPU Python environment and freeze worker")
    assert freeze["env"]["LOCALSR_PRIVATE_PREVIEW_MEDIA"] == "1"
    uses = [
        str(step.get("uses", ""))
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
    ]
    assert not any("upload-artifact" in use for use in uses)


def test_the_real_app_smoke_seeds_the_settings_document_the_host_reads():
    """Without schema_version the host takes the seeded file for unreadable, keeps it for
    "Recover settings" and starts on defaults, so the smoke would test an unseeded app."""
    import re

    rust = (ROOT / "desktop/src-tauri/src/settings.rs").read_text(encoding="utf-8")
    smoke = (ROOT / "desktop/realapp/smoke.mjs").read_text(encoding="utf-8")
    host = re.search(r"^const SCHEMA_VERSION: u64 = (\d+);", rust, re.M)
    seeded = re.search(r"^export const SETTINGS_SCHEMA_VERSION = (\d+);", smoke, re.M)
    assert host and seeded and host.group(1) == seeded.group(1)
    assert "schema_version: SETTINGS_SCHEMA_VERSION, ui: settings, recipes: []" in smoke


def test_production_webview2_config_never_enables_remote_debugging():
    """Production builds must never pass --remote-debugging-port to WebView2; forwarding
    WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS for elevated CI runners stays strictly behind the
    Windows devdiag feature and LOCALSR_DEVDIAG=1."""
    import json

    tauri_conf = json.loads(
        (ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8")
    )
    for window in tauri_conf["app"]["windows"]:
        args = str(window.get("additionalBrowserArgs") or "")
        assert "remote-debugging" not in args.lower()
        assert not args

    lib_rs = (ROOT / "desktop/src-tauri/src/lib.rs").read_text(encoding="utf-8")
    assert "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS" in lib_rs
    assert 'cfg(all(target_os = "windows", feature = "devdiag"))' in lib_rs
    assert "LOCALSR_DEVDIAG" in lib_rs
    assert "msWebOOUI,msPdfOOUI,msSmartScreenProtection" in lib_rs


def test_real_app_smoke_cancels_a_large_job_mid_flight():
    """T46(i): the cancel flow must use a large enough input and assert 'cancelled' so it
    proves mid-run cancellation rather than letting the job finish before cancel lands."""
    import re

    smoke = (ROOT / "desktop/realapp/smoke.mjs").read_text(encoding="utf-8")
    size = re.search(r"^export const CANCEL_INPUT_SIZE = (\d+);", smoke, re.M)
    assert size and int(size.group(1)) >= 1024
    assert "settledAfterCancel.job.status" in smoke
    assert "'cancelled'" in smoke
    assert "assert.equal(\n      settledAfterCancel.job.status,\n      'cancelled'," in smoke


def test_ci_runs_sha_pinned_dependency_review_on_pull_requests():
    import re

    job = _workflow("ci.yml")["jobs"]["dependency-review"]
    assert job["if"] == "github.event_name == 'pull_request'"
    assert job["permissions"] == {"contents": "read"}
    steps = job["steps"]
    checkout = next(s for s in steps if str(s.get("uses", "")).startswith("actions/checkout@"))
    assert (checkout.get("with") or {}).get("persist-credentials") is False
    review = next(
        s for s in steps if str(s.get("uses", "")).startswith("actions/dependency-review-action@")
    )
    assert re.fullmatch(r"actions/dependency-review-action@[0-9a-f]{40}", review["uses"])


@pytest.mark.parametrize(
    ("workflow_name", "job_names"),
    [
        ("windows-installers.yml", ("attach", "attach-labs")),
        ("linux-appimages.yml", ("attach", "attach-labs")),
        ("attach-release-assets.yml", ("attach",)),
    ],
)
def test_release_attach_jobs_attest_build_provenance_for_uploaded_assets(
    workflow_name: str, job_names: tuple[str, ...]
):
    import re

    workflow = _workflow(workflow_name)
    for job_name in job_names:
        job = workflow["jobs"][job_name]
        perms = job.get("permissions") or {}
        assert perms.get("id-token") == "write", (workflow_name, job_name)
        assert perms.get("attestations") == "write", (workflow_name, job_name)
        attest = next(
            s
            for s in job["steps"]
            if str(s.get("uses", "")).startswith("actions/attest-build-provenance@")
        )
        assert re.fullmatch(r"actions/attest-build-provenance@[0-9a-f]{40}", attest["uses"])
        condition = str(attest.get("if", ""))
        assert "github.event_name != 'pull_request'" in condition
        assert "!github.event.repository.fork" in condition
        assert (attest.get("with") or {}).get("subject-checksums") == (
            "${{ runner.temp }}/attest-checksums.txt"
        )
