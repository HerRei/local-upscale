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
        "macOS-x86_64-Labs.app.tar.gz",
        "darwin-x86_64-cpu-native",
        "prepare_engine_payload.py --target macos-x86_64-cpu",
        "engine-chunks",
        "--arch x86_64",
        "LibRaw-0.21.4.tar.gz",
        "--platform macos-x86_64",
        "merge-platform",
        "scripts/upgrade_check.py --target macos-x86_64-cpu",
        "--from v0.8.0-beta",
        "--fetch-delta-seed --test-engine-delta",
    ):
        assert expected in out, f"missing {expected!r} in dry-run output"
    assert "skipping upgrade_check.py" not in out
    assert not feed.exists()


def test_release_macos_intel_script_file_names_match_the_release_registry() -> None:
    """verify_prepared_release.py reads these names from release_targets.update_files."""
    import release_targets

    text = (ROOT / "scripts" / "release_macos_intel.sh").read_text(encoding="utf-8")
    files = release_targets.update_files(release_targets.target("macos-x86_64-cpu"), "@V@")
    stem = files["package"].rsplit(".", 1)[0]
    assert f'ENGINE_STEM="{stem.replace("@V@", "$VERSION")}"' in text
    assert f'DMG="$OUT/{files["package"].replace("@V@", "$VERSION")}"' in text
    assert f'UPDATE="$OUT/{files["update_package"].replace("@V@", "$VERSION")}"' in text
    # The feed entry the embedded Python writes must name the same update archive.
    assert "macOS-x86_64.app.tar.gz" not in text
    portable = files["portable_zip"].replace("@V@", "$VERSION") if "portable_zip" in files else None
    if portable:
        assert f'PORTABLE="$OUT/{portable}"' in text


def test_intel_mac_smoke_workflow_is_b_tier_and_never_required() -> None:
    workflow_path = ROOT / ".github" / "workflows" / "intel-mac-smoke.yml"
    assert workflow_path.is_file()
    raw = workflow_path.read_text(encoding="utf-8")
    parsed = yaml.safe_load(raw)
    assert isinstance(parsed, dict)

    triggers = parsed.get(True) or parsed.get("on")
    # By hand, and on every release branch and tag: the Intel Mac label goes only once the
    # packaged app job is green on the release commit (docs/releasing.md).
    assert set(triggers) == {"workflow_dispatch", "push"}
    assert triggers["push"] == {"branches": ["release/**"], "tags": ["v*"]}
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

    assert "intel-mac-app" in jobs
    app_script = "\n".join(str(step.get("run", "")) for step in jobs["intel-mac-app"]["steps"])
    assert "upgrade_check.bounded_releases_for" in app_script
    assert "scripts/upgrade_check.py --target" in app_script
    assert "--fetch-delta-seed --test-engine-delta" in app_script

    required_yml = (ROOT / ".github" / "workflows" / "required.yml").read_text(encoding="utf-8")
    assert "intel-mac-smoke" not in required_yml
    assert parsed["name"] not in required_yml
    assert "intel-mac-smoke.yml" not in required_checks.WATCHED


_FAKE_ARCH = r"""#!/usr/bin/env python3
import json
import os
import sys

args = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as log:
    log.write(json.dumps(args) + "\n")
if args[:1] != ["-x86_64"] or len(args) < 2:
    sys.exit(64)
rest = args[2:]


def option(name):
    return rest[rest.index(name) + 1] if name in rest else None


if rest[:1] == ["-c"]:
    if "sysconfig" in rest[1]:
        print(os.environ["FAKE_PLATLIB"])
    elif "older_releases_for" in rest[1] or "bounded_releases_for" in rest[1]:
        print("v0.8.0-beta")
    sys.exit(0)
if rest[:1] == ["-"]:
    sys.stdin.read()
    sys.exit(0)
script = rest[0] if rest else ""
if script.endswith(os.environ["FAKE_STOP_AT"]):
    if script.endswith("build_source_bundle.py"):
        environment = option("--environment")
        if not environment or not os.path.isfile(environment):
            print(f"FileNotFoundError: {environment}", file=sys.stderr)
            sys.exit(1)
    sys.exit(99)
if script.endswith("verify_macos_deployment.py"):
    tree = option("--tree")
    if not tree or not os.path.isdir(tree):
        print("No Mach-O files or Metal libraries found.")
        sys.exit(1)
sys.exit(0)
"""

_FAKE_DITTO = r"""#!/usr/bin/env bash
set -euo pipefail
if [[ "$1" == "-c" ]]; then
  : > "${@: -1}"
  exit 0
fi
mkdir -p "$2/Contents/MacOS"
printf '#!/bin/sh\nexit 0\n' > "$2/Contents/MacOS/localsr-next"
chmod +x "$2/Contents/MacOS/localsr-next"
cat > "$2/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleShortVersionString</key><string>0</string>
<key>CFBundleVersion</key><string>0</string>
</dict></plist>
PLIST
"""


def _fake_intel_release_repo(tmp_path: Path) -> tuple[Path, dict[str, str], Path, Path]:
    """A throwaway repo and PATH of fakes so the real (non-dry-run) script path can run."""
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    script = repo / "scripts" / "release_macos_intel.sh"
    script.write_bytes((SCRIPTS / "release_macos_intel.sh").read_bytes())
    script.chmod(0o755)
    (repo / "pyproject.toml").write_text('[project]\nversion = "0.8.0-beta"\n', encoding="utf-8")
    (repo / "scripts" / "release_targets.py").write_text(
        "print('LOCALSR_ENGINE_ID=macos-x86_64-cpu-0123')\n", encoding="utf-8"
    )
    (repo / "packaging" / "updates").mkdir(parents=True)
    (repo / "packaging" / "updates" / "production.pub").write_text("pub\n", encoding="utf-8")
    for folder in (
        "build/lgpl-media/dist/corresponding-source",
        "build/lgpl-media/opencv/corresponding-source",
    ):
        (repo / folder).mkdir(parents=True)
    (repo / "build" / "extra-sources").mkdir(parents=True)
    for name in ("LibRaw-0.21.4.tar.gz", "gcc-11.3.0-2.tar.gz"):
        (repo / "build" / "extra-sources" / name).write_bytes(b"src")
    chunks = repo / "desktop/src-tauri/target/release/engine-chunks"
    chunks.parent.mkdir(parents=True)
    chunks.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    chunks.chmod(0o755)
    feed = tmp_path / "beta.json"
    feed.write_text("{}\n", encoding="utf-8")
    venv_python = tmp_path / "venv-x86" / "bin" / "python"
    venv_python.parent.mkdir(parents=True)
    venv_python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    venv_python.chmod(0o755)
    platlib = tmp_path / "venv-x86" / "lib" / "python3.11" / "site-packages"
    platlib.mkdir(parents=True)

    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    fakes = {
        "arch": _FAKE_ARCH,
        "ditto": _FAKE_DITTO,
        "uv": "#!/bin/sh\necho 'torch==2.15.0'\necho 'numpy==2.3.0'\n",
        "git": '#!/bin/sh\n[ "$1" = rev-parse ] && echo 0123456789abcdef\nexit 0\n',
        "xcode-select": "#!/bin/sh\necho /Applications/Xcode.app/Contents/Developer\n",
        "brew": "#!/bin/sh\necho /nonexistent/rustup\n",
        "xcrun": (
            "#!/bin/sh\ncase \" $* \" in *' notarytool '*) "
            'echo \'{"status": "Accepted", "id": "fake"}\';; esac\nexit 0\n'
        ),
    }
    for name in ("codesign", "spctl", "tmutil", "cargo"):
        fakes[name] = "#!/bin/sh\nexit 0\n"
    for name, body in fakes.items():
        path = fake_bin / name
        path.write_text(body, encoding="utf-8")
        path.chmod(0o755)

    log = tmp_path / "arch.log"
    env = {
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "HOME": str(tmp_path / "home"),
        "TMPDIR": str(tmp_path),
        "LOCALSR_NO_LEADERBOARD": "1",
        "LOCALSR_X86_VENV": str(tmp_path / "venv-x86"),
        "LOCALSR_MIN_FREE_GB": "0",
        "FAKE_LOG": str(log),
        "FAKE_PLATLIB": str(platlib),
    }
    return script, env, log, feed


def _logged_argvs(log: Path) -> list[list[str]]:
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()]


def _run_intel_release(tmp_path: Path, stop_at: str):
    script, env, log, feed = _fake_intel_release_repo(tmp_path)
    env["FAKE_STOP_AT"] = stop_at
    result = subprocess.run(
        ["bash", str(script), "--feed", str(feed)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    out_dir = script.parents[1] / "build" / "release-0.8.0-beta-x86_64"
    return result, _logged_argvs(log), env, out_dir


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_intel_real_run_verifies_the_x86_venv_platlib(tmp_path: Path) -> None:
    """The non-dry-run path passes no dry-run placeholder, and checks the real x86 platlib."""
    result, argvs, env, _out = _run_intel_release(tmp_path, "build_tauri_preview.py")
    assert result.returncode == 99, result.stdout + result.stderr
    for argv in argvs:
        for arg in argv:
            assert not (arg.startswith("<") and arg.endswith(">")), argv
    deployment = [a for a in argvs if any(x.endswith("verify_macos_deployment.py") for x in a)]
    assert deployment and deployment[0][deployment[0].index("--tree") + 1] == env["FAKE_PLATLIB"]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_intel_real_run_writes_the_environment_file(tmp_path: Path) -> None:
    """build_source_bundle.py --environment reads mac-x86_64-environment.txt: the freeze
    step must write it, not print it."""
    result, _argvs, _env, out_dir = _run_intel_release(tmp_path, "build_tauri_preview.py")
    assert result.returncode == 99, result.stdout + result.stderr
    environment = out_dir / "mac-x86_64-environment.txt"
    assert environment.read_text(encoding="utf-8") == "torch==2.15.0\nnumpy==2.3.0\n"


@pytest.mark.skipif(sys.platform != "darwin", reason="PlistBuddy and bsdtar run for real")
def test_release_macos_intel_real_run_reaches_source_bundle_with_environment(
    tmp_path: Path,
) -> None:
    """Signing, notarisation, chunk and upgrade-check steps run (faked) up to the source bundle,
    which needs the environment file the freeze step wrote."""
    result, argvs, _env, _out = _run_intel_release(tmp_path, "build_source_bundle.py")
    assert result.returncode == 99, result.stdout + result.stderr
    assert any(a[2].endswith("sign_macos_keychain.py") for a in argvs if len(a) > 2)
    upgrade_calls = [a for a in argvs if len(a) > 2 and a[2].endswith("upgrade_check.py")]
    assert len(upgrade_calls) == 1
    assert "--target" in upgrade_calls[0]
    assert upgrade_calls[0][upgrade_calls[0].index("--target") + 1] == "macos-x86_64-cpu"
    assert "--from" in upgrade_calls[0]
    assert upgrade_calls[0][upgrade_calls[0].index("--from") + 1] == "v0.8.0-beta"


def _run_macos_labs_hook(
    tmp_path: Path, intel_exit: int
) -> tuple[subprocess.CompletedProcess, Path]:
    """Run release_macos_beta.sh's B-tier block as written, with the registry and the Intel
    script faked."""
    source = (SCRIPTS / "release_macos_beta.sh").read_text(encoding="utf-8")
    start = source.index('step "optional macOS B-tier (Labs) targets"')
    end = source.index('step "done"', start)
    repo = tmp_path / "repo"
    (repo / "scripts").mkdir(parents=True)
    (repo / "scripts" / "release_targets.py").write_text(
        "import json\nprint(json.dumps({'include': [{'id': 'macos-x86_64-cpu'}]}))\n",
        encoding="utf-8",
    )
    calls = tmp_path / "intel-calls.txt"
    intel = repo / "scripts" / "release_macos_intel.sh"
    intel.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\nexit {intel_exit}\n', encoding="utf-8")
    intel.chmod(0o755)
    out = repo / "build" / "release-0.8.0-beta"
    block = (
        "set -euo pipefail\n"
        "step() { printf '\\n==> %s\\n' \"$1\"; }\n"
        f'OUT="{out}"\n' + source[start:end]
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith("LOCALSR_")}
    result = subprocess.run(
        ["bash", "-c", block], cwd=repo, capture_output=True, text=True, env=env, check=False
    )
    return result, calls


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_beta_labs_hook_runs_the_intel_release_script(tmp_path: Path) -> None:
    result, calls = _run_macos_labs_hook(tmp_path, intel_exit=0)
    assert result.returncode == 0, result.stdout + result.stderr
    out = tmp_path / "repo" / "build" / "release-0.8.0-beta"
    assert calls.read_text(encoding="utf-8").split() == ["--feed", f"{out}/beta.json"]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_beta_labs_hook_failure_never_blocks_the_arm64_release(
    tmp_path: Path,
) -> None:
    result, calls = _run_macos_labs_hook(tmp_path, intel_exit=1)
    assert result.returncode == 0, result.stdout + result.stderr
    assert calls.is_file()
    assert "macos-x86_64-cpu failed" in result.stderr


# The x86_64 venv must hold exactly the lock: every package, nothing more (release review B-S1).

_LOCK = """# Generated by scripts/lock_backend_requirements.py
--index-url https://pypi.org/simple

numpy==1.26.4 \\
    --hash=sha256:aaaa
Pillow==13.0.0 \\
    --hash=sha256:bbbb
torch==2.2.2 \\
    --hash=sha256:cccc
typing_extensions==4.16.0 \\
    --hash=sha256:dddd
"""


def _lock_checker():
    return _load_module("check_locked_environment", SCRIPTS / "check_locked_environment.py")


def test_locked_environment_reads_every_locked_package() -> None:
    checker = _lock_checker()
    assert checker.locked_versions(_LOCK) == {
        "numpy": "1.26.4",
        "pillow": "13.0.0",
        "torch": "2.2.2",
        "typing-extensions": "4.16.0",
    }
    real = checker.locked_versions(
        (ROOT / "requirements/locks/macos-x86_64-cpu.txt").read_text(encoding="utf-8")
    )
    assert real["torch"] == "2.2.2"
    assert {"pillow", "opencv-python-headless", "av", "tifffile", "spandrel"} <= set(real)


def test_locked_environment_refuses_any_drift_from_the_lock() -> None:
    checker = _lock_checker()
    locked = checker.locked_versions(_LOCK)
    exact = dict(locked)
    assert checker.problems(locked, exact, set()) == []
    # The build tools that are not shipped may be there; the lock still holds for the rest.
    assert checker.problems(locked, {**exact, "dmgbuild": "1.6.7"}, {"dmgbuild"}) == []

    newer_pillow = {**exact, "pillow": "13.1.0"}
    assert checker.problems(locked, newer_pillow, set()) == [
        "pillow 13.1.0 is installed, the lock requires 13.0.0"
    ]
    missing = {name: version for name, version in exact.items() if name != "torch"}
    assert checker.problems(locked, missing, set()) == ["torch==2.2.2 is locked but not installed"]
    extra = {**exact, "requests-toolbelt": "1.0.0"}
    assert checker.problems(locked, extra, {"dmgbuild"}) == [
        "requests-toolbelt==1.0.0 is installed but not in the lock"
    ]


def test_locked_environment_checks_the_recorded_freeze(tmp_path: Path) -> None:
    checker = _lock_checker()
    lock = tmp_path / "lock.txt"
    lock.write_text(_LOCK, encoding="utf-8")
    project = tmp_path / "checkout"
    project.mkdir()
    good = (
        "dmgbuild==1.6.7\nnumpy==1.26.4\npillow==13.0.0\ntorch==2.2.2\n"
        f"typing-extensions==4.16.0\n-e {project.as_uri()}\n"
    )
    freeze = tmp_path / "freeze.txt"
    freeze.write_text(good, encoding="utf-8")
    base = ["--lock", str(lock), "--freeze", str(freeze), "--project-root", str(project)]
    assert checker.main([*base, "--allow", "dmgbuild"]) == 0
    # Without the allowance the build tool is an unlocked extra.
    assert checker.main(base) == 1

    other = tmp_path / "other"
    other.mkdir()
    for drifted in (
        good.replace("pillow==13.0.0", "pillow==13.1.0"),
        good.replace("torch==2.2.2\n", ""),
        good + "torch-extra==0.1\n",
        good + f"-e {other.as_uri()}\n",
        good + "numpy2 @ https://example.invalid/numpy2.whl\n",
    ):
        freeze.write_text(drifted, encoding="utf-8")
        assert checker.main([*base, "--allow", "dmgbuild"]) == 1, drifted


def test_locked_environment_reads_the_running_interpreter() -> None:
    from importlib.metadata import version

    checker = _lock_checker()
    installed = checker.running_versions()
    assert installed["pytest"] == version("pytest")


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="executes scripts/release_macos_intel.sh, a macOS-only script, as a program; "
    "Windows has no exec bit and no POSIX shell to run it",
)
def test_release_macos_intel_dry_run_checks_the_whole_venv_against_the_lock(
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        [str(SCRIPTS / "release_macos_intel.sh"), "--dry-run", "--feed", str(tmp_path / "b.json")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "LOCALSR_LEADERBOARD_URL"},
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    checks = [
        line
        for line in result.stdout.splitlines()
        if "check_locked_environment.py" in line and line.startswith("+ arch -x86_64")
    ]
    assert len(checks) == 2, result.stdout
    assert all("--lock requirements/locks/macos-x86_64-cpu.txt" in line for line in checks)
    assert "--freeze" not in checks[0]
    assert "mac-x86_64-environment.txt" in checks[1]


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_intel_real_run_stops_before_building_when_the_venv_drifted(
    tmp_path: Path,
) -> None:
    """A failing lock check (the fake answers 99) ends the run before anything is built."""
    result, argvs, _env, _out = _run_intel_release(tmp_path, "check_locked_environment.py")
    assert result.returncode == 99, result.stdout + result.stderr
    scripts = [Path(argv[2]).name for argv in argvs if len(argv) > 2]
    assert "check_locked_environment.py" in scripts
    assert "build_tauri_preview.py" not in scripts
    assert "sign_macos_keychain.py" not in scripts
    first = next(
        argv for argv in argvs if len(argv) > 2 and argv[2].endswith("check_locked_environment.py")
    )
    assert first[first.index("--lock") + 1] == "requirements/locks/macos-x86_64-cpu.txt"
    assert "--freeze" not in first


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_intel_real_run_checks_the_recorded_freeze_before_building(
    tmp_path: Path,
) -> None:
    result, argvs, _env, out_dir = _run_intel_release(tmp_path, "build_tauri_preview.py")
    assert result.returncode == 99, result.stdout + result.stderr
    checks = [
        argv for argv in argvs if len(argv) > 2 and argv[2].endswith("check_locked_environment.py")
    ]
    assert len(checks) == 2, checks
    frozen = checks[1]
    assert frozen[frozen.index("--freeze") + 1] == str(out_dir / "mac-x86_64-environment.txt")
    assert frozen[frozen.index("--lock") + 1] == "requirements/locks/macos-x86_64-cpu.txt"


# Carbon review P3-7 and P3-4 (release review 12-23).


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="runs the macOS-only release shell scripts under bash with POSIX fakes on PATH; the "
    "Windows runner's bash is the WSL stub and has no distribution installed",
)
def test_release_macos_intel_names_a_missing_venv_before_reading_the_version(
    tmp_path: Path,
) -> None:
    """macOS's own python3 has no tomllib: a missing venv must be named, not a traceback."""
    script, env, _log, feed = _fake_intel_release_repo(tmp_path)
    old_python = tmp_path / "bin" / "python3"
    old_python.write_text(
        "#!/bin/sh\necho \"ModuleNotFoundError: No module named 'tomllib'\" >&2\nexit 1\n",
        encoding="utf-8",
    )
    old_python.chmod(0o755)
    env["LOCALSR_X86_VENV"] = str(tmp_path / "no-such-venv")
    env["FAKE_STOP_AT"] = "build_tauri_preview.py"
    result = subprocess.run(
        ["bash", str(script), "--feed", str(feed)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "missing x86_64 venv python" in result.stderr
    assert "tomllib" not in result.stderr

    # With the venv there, a python3 without tomllib is named plainly.
    env["LOCALSR_X86_VENV"] = str(tmp_path / "venv-x86")
    result = subprocess.run(
        ["bash", str(script), "--feed", str(feed)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "could not read the version from pyproject.toml" in result.stderr


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="executes scripts/release_macos_intel.sh, a macOS-only script, as a program; "
    "Windows has no exec bit and no POSIX shell to run it",
)
def test_release_macos_intel_dry_run_clears_old_app_packs_before_build_app(
    tmp_path: Path,
) -> None:
    result = subprocess.run(
        [str(SCRIPTS / "release_macos_intel.sh"), "--dry-run", "--feed", str(tmp_path / "b.json")],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "LOCALSR_LEADERBOARD_URL"},
        check=False,
    )
    assert result.returncode == 0, result.stderr + result.stdout
    lines = result.stdout.splitlines()
    clear = next(
        i
        for i, line in enumerate(lines)
        if line.startswith("+ rm -f") and ".app-chunks.pack-" in line
    )
    build = next(i for i, line in enumerate(lines) if " build-app " in line)
    assert clear < build
    assert ".app-chunks.json.zst.sig" in lines[clear]


@pytest.mark.skipif(sys.platform != "darwin", reason="PlistBuddy and bsdtar run for real")
def test_release_macos_intel_real_run_removes_stale_app_packs_before_build_app(
    tmp_path: Path,
) -> None:
    script, env, _log, feed = _fake_intel_release_repo(tmp_path)
    out_dir = script.parents[1] / "build" / "release-0.8.0-beta-x86_64"
    out_dir.mkdir(parents=True)
    stale = out_dir / "LocalSR-v0.8.0-beta-macOS-x86_64-Labs.app-chunks.pack-0009"
    stale.write_bytes(b"old pack")
    seen = tmp_path / "packs-at-build-app.txt"
    chunks = script.parents[1] / "desktop/src-tauri/target/release/engine-chunks"
    chunks.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = build-app ]; then\n'
        f'  ls "{out_dir}" > "{seen}"\n'
        "  exit 99\n"
        "fi\n"
        "exit 0\n",
        encoding="utf-8",
    )
    env["FAKE_STOP_AT"] = "no-script-stops-here.py"
    result = subprocess.run(
        ["bash", str(script), "--feed", str(feed)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 99, result.stdout + result.stderr
    assert stale.name not in seen.read_text(encoding="utf-8")


def test_intel_mac_arch_sweep_runs_catalog_shapes_and_reports_failures(
    monkeypatch, tmp_path: Path
) -> None:
    sweep = _load_module("intel_mac_arch_sweep", SCRIPTS / "intel_mac_arch_sweep.py")
    quick = "pulse_cacbe07b"  # LocalSR Photo S and its siblings: 2.5 MB of generated weights
    result = sweep.sweep([quick], mps_check=False)
    row = result["profiles"][quick]
    assert row["status"] == "ok", row
    assert "localsr_quick_x4_v1" in row["models"]
    assert result["failed"] == []

    def broken(_path, _device):
        raise RuntimeError("Your CPU does not support FBGEMM.")

    monkeypatch.setattr(sweep, "_run", broken)
    output = tmp_path / "sweep.json"
    assert sweep.main(["--output", str(output), "--profile", quick, "--no-mps-check"]) == 1
    report = json.loads(output.read_text(encoding="utf-8"))
    assert report["failed"] == [quick]
    assert "FBGEMM" in report["profiles"][quick]["error"]


def test_intel_mac_arch_sweep_covers_every_benchmark_profile() -> None:
    from localsr.core import benchmark_sweep

    profiles = benchmark_sweep.profiles()["profiles"]
    workflow = (ROOT / ".github" / "workflows" / "intel-mac-smoke.yml").read_text(encoding="utf-8")
    assert "scripts/intel_mac_arch_sweep.py" in workflow
    # The sweep runs every profile by default, so a new catalog shape is covered on Intel.
    assert "--profile" not in workflow
    assert len(profiles) >= 10


def test_locked_environment_reads_a_windows_editable_uri(monkeypatch) -> None:
    """`uv pip freeze` on Windows writes `-e file:///C:/...`; that must name C:\\..., not /C:/..."""
    import nturl2path

    checker = _lock_checker()
    monkeypatch.setattr(checker, "url2pathname", nturl2path.url2pathname)
    path = checker._editable_path("file:///C:/Users/a%20b/checkout")
    assert str(path).replace("\\", "/") == "C:/Users/a b/checkout"


def _intel_workflow() -> dict:
    return yaml.safe_load(
        (ROOT / ".github" / "workflows" / "intel-mac-smoke.yml").read_text(encoding="utf-8")
    )


def test_the_intel_mac_source_smoke_runs_the_media_and_image_tests() -> None:
    job = _intel_workflow()["jobs"]["intel-mac-smoke"]
    step = next(s for s in job["steps"] if s.get("name") == "Run Intel Mac media and image tests")
    assert step.get("if") == "${{ !cancelled() }}"
    assert "continue-on-error" not in step
    for test_file in (
        "tests/test_system_codecs.py",
        "tests/test_image_io.py",
        "tests/test_16bit_pipeline.py",
        "tests/test_png_writer.py",
        "tests/test_vimage_resize.py",
    ):
        assert test_file in step["run"]
        assert (ROOT / test_file).is_file()


def test_the_intel_mac_app_job_builds_the_release_app_and_runs_it_from_the_dmg() -> None:
    job = _intel_workflow()["jobs"]["intel-mac-app"]
    assert job["runs-on"] == "macos-15-intel"
    # A failure must show: the download keeps its label while this job is red.
    assert "continue-on-error" not in job
    script = "\n".join(str(step.get("run", "")) for step in job["steps"])
    assert "--require-hashes" in script and "$LOCK_FILE" in script
    assert job["env"]["LOCK_FILE"] == "requirements/locks/macos-x86_64-cpu.txt"
    # The release venv's Python (uv's managed x86_64 CPython), whose layout the licence gate knows.
    assert "--managed-python --python cpython-3.11" in script and "-macos-x86_64-none" in script
    # The release's media runtime and checks, as in release_macos_intel.sh.
    assert "packaging/ffmpeg/install_media_runtime.py" in script
    assert "--private-preview-media" not in script
    assert 'scripts/release_targets.py --update-env "$TARGET_ID"' in script
    assert job["env"]["TARGET_ID"] == "macos-x86_64-cpu"
    assert 'build_tauri_preview.py --target "$RUST_TARGET" --skip-checks --bundles app' in script
    assert job["env"]["RUST_TARGET"] == "x86_64-apple-darwin"
    assert "verify_macho_tree.py" in script and "--require x86_64" in script
    assert "make_macos_dmg.py" in script and "--unsigned" in script
    assert "verify_tauri_release_package.py" in script and "--architecture x86_64" in script
    assert 'scripts/smoke_intel_mac_app.py "$DMG"' in script
    assert "sysctl.proc_translated" in script
    # Only the reports leave the runner, never the unsigned app.
    upload = next(s for s in job["steps"] if "upload-artifact" in str(s.get("uses", "")))
    assert ".dmg" not in upload["with"]["path"] and ".app" not in upload["with"]["path"]


def test_ci_checks_the_x86_64_mac_host() -> None:
    ci = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    job = ci["jobs"]["test-macos"]
    toolchain = next(s for s in job["steps"] if "rust-toolchain" in str(s.get("uses", "")))
    assert "x86_64-apple-darwin" in toolchain["with"]["targets"]
    runs = [str(step.get("run", "")) for step in job["steps"]]
    assert "cargo check --locked --target x86_64-apple-darwin --all-targets" in runs


def _smoke_app():
    return _load_module("smoke_intel_mac_app", SCRIPTS / "smoke_intel_mac_app.py")


@pytest.mark.parametrize(
    ("machine", "values", "native"),
    [
        ("x86_64", {"sysctl.proc_translated": None, "hw.optional.arm64": None}, True),
        ("x86_64", {"sysctl.proc_translated": "0", "hw.optional.arm64": None}, True),
        # Rosetta: an x86_64 process on Apple silicon proves nothing about Intel Macs.
        ("x86_64", {"sysctl.proc_translated": "1", "hw.optional.arm64": "1"}, False),
        ("arm64", {"sysctl.proc_translated": "0", "hw.optional.arm64": "1"}, False),
    ],
)
def test_the_app_smoke_refuses_anything_but_a_native_intel_mac(machine, values, native) -> None:
    smoke = _smoke_app()
    report = smoke.processor_report(lambda name: values.get(name), machine=machine)
    if native:
        smoke.check_native_x86_64(report)
    else:
        with pytest.raises(RuntimeError):
            smoke.check_native_x86_64(report)


def test_the_app_smoke_wants_x86_64_only_programs(tmp_path: Path) -> None:
    smoke = _smoke_app()
    app = tmp_path / "LocalSR.app"
    for path in smoke.app_binaries(app).values():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"")
    assert smoke.check_binaries(app, archs=lambda path: ["x86_64"]) == {
        "host": ["x86_64"],
        "worker": ["x86_64"],
        "media_helper": ["x86_64"],
    }
    with pytest.raises(RuntimeError, match="not x86_64 only"):
        smoke.check_binaries(app, archs=lambda path: ["arm64", "x86_64"])
    (app / "Contents" / "Resources" / "engine" / "localsr-media").unlink()
    with pytest.raises(RuntimeError, match="media_helper"):
        smoke.check_binaries(app, archs=lambda path: ["x86_64"])


def test_the_app_smoke_refuses_core_ml_mlx_editing_and_newer_torch_paths() -> None:
    smoke = _smoke_app()
    absent = smoke.edition_absent_features()
    assert {"image_edit", "edit_expand", "video_flashvsr", "video_seedvr2"} <= absent
    assert {"image_kandinsky_sr", "image_vosr", "image_dereflect"} <= absent
    good = (["image", "video_frame", "diagnosis"], ["spandrel_image"], [{"id": "cpu"}])
    smoke.check_edition(*good, absent)
    # The VM's virtual GPU may show torch a Metal device; without a Neural Engine that is fine.
    smoke.check_edition(good[0], good[1], [{"id": "mps", "neural_engine": False}], absent)
    with pytest.raises(RuntimeError, match="image_edit"):
        smoke.check_edition([*good[0], "image_edit"], good[1], good[2], absent)
    with pytest.raises(RuntimeError, match="video engines"):
        smoke.check_edition(good[0], ["spandrel_image", "flashvsr"], good[2], absent)
    with pytest.raises(RuntimeError, match="Neural Engine"):
        smoke.check_edition(good[0], good[1], [{"id": "mps", "neural_engine": True}], absent)


def test_the_worker_imports_without_apple_silicon_only_modules() -> None:
    """MLX and coremltools exist only on Apple silicon (neither is in the Intel Mac lock).
    Every module the worker imports later must load without them, as on an Intel Mac."""
    code = (
        "import importlib.abc, sys\n"
        "class Block(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, name, path=None, target=None):\n"
        "        if name.split('.')[0] in {'mlx', 'coremltools'}:\n"
        "            raise ModuleNotFoundError(f'No module named {name!r} (Intel Mac)')\n"
        "        return None\n"
        "sys.meta_path.insert(0, Block())\n"
        "for name in [n for n in sys.modules if n.split('.')[0] in {'mlx', 'coremltools'}]:\n"
        "    del sys.modules[name]\n"
        "from localsr.worker.server import import_check\n"
        "sys.exit(import_check())\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", code],
        env={**os.environ, "PYTHONPATH": str(ROOT / "src")},
        capture_output=True,
        text=True,
        timeout=900,
        check=False,
    )
    lines = result.stdout.strip().splitlines()
    assert lines, result.stderr[-4000:]
    report = json.loads(lines[-1])
    assert report["checked"] > 0
    assert report["failed"] == {}, report
    assert result.returncode == 0, result.stderr[-4000:]


def test_release_macos_beta_passes_explicit_aarch64_arch_to_build_app_and_honors_cargo_target_dir() -> (
    None
):
    text = (SCRIPTS / "release_macos_beta.sh").read_text(encoding="utf-8")
    build_app_match = next(
        (line for line in text.splitlines() if "--arch" in line and "aarch64" in line),
        None,
    )
    assert build_app_match is not None, (
        "release_macos_beta.sh must pass --arch aarch64 to build-app"
    )
    assert "CARGO_TARGET_DIR" in text
    assert 'ditto "desktop/src-tauri/target/' not in text
    assert 'ENGINE_CHUNKS_BIN="desktop/src-tauri/target/' not in text


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="executes scripts/release_macos_intel.sh, a macOS-only script",
)
def test_release_macos_intel_preflight_rejects_with_portable_zip_when_disabled(
    tmp_path: Path,
) -> None:
    feed = tmp_path / "beta.json"
    result = subprocess.run(
        [
            str(SCRIPTS / "release_macos_intel.sh"),
            "--dry-run",
            "--with-portable-zip",
            "--feed",
            str(feed),
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={k: v for k, v in os.environ.items() if k != "LOCALSR_LEADERBOARD_URL"},
        check=False,
    )
    assert result.returncode != 0
    assert "portable_zip" in result.stderr
    assert "build_tauri_preview.py" not in result.stdout


@pytest.mark.skipif(sys.platform != "darwin", reason="PlistBuddy and bsdtar run for real")
def test_release_macos_intel_honors_cargo_target_dir_and_writes_clean_checksums(
    tmp_path: Path,
) -> None:
    verify_prepared = _load_module(
        "verify_prepared_release", SCRIPTS / "verify_prepared_release.py"
    )
    script, env, _log, feed = _fake_intel_release_repo(tmp_path)
    repo = script.parents[1]
    # Remove the default target directory's engine-chunks binary so only CARGO_TARGET_DIR works.
    default_chunks = repo / "desktop/src-tauri/target/release/engine-chunks"
    default_chunks.unlink()
    custom_target = tmp_path / "custom-cargo-target"
    custom_chunks = custom_target / "release" / "engine-chunks"
    custom_chunks.parent.mkdir(parents=True)
    stem = "LocalSR-v0.8.0-beta-macOS-x86_64-Labs"
    out_dir = repo / "build" / "release-0.8.0-beta-x86_64"
    engine_out = out_dir / "engine"
    build_app_args = tmp_path / "build-app-args.json"
    custom_chunks.write_text(
        "#!/usr/bin/env python3\n"
        "import json, pathlib, sys\n"
        "cmd = sys.argv[1]\n"
        f"out_dir = pathlib.Path({str(out_dir)!r})\n"
        f"engine_out = pathlib.Path({str(engine_out)!r})\n"
        f"stem = {stem!r}\n"
        "if cmd == 'build':\n"
        "    (engine_out / f'{stem}.engine-chunks.json.zst').write_bytes(b'idx')\n"
        "    (engine_out / f'{stem}.engine-chunks.pack-0001').write_bytes(b'pack')\n"
        "elif cmd == 'build-app':\n"
        f"    pathlib.Path({str(build_app_args)!r}).write_text(json.dumps(sys.argv[1:]))\n"
        "    (out_dir / f'{stem}.app-chunks.json.zst').write_bytes(b'appidx')\n"
        "    (out_dir / f'{stem}.app-chunks.pack-0001').write_bytes(b'apppack')\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    custom_chunks.chmod(0o755)

    # Extend fake arch so prepare_engine_payload, make_macos_dmg, build_source_bundle and sign create outputs.
    arch_fake = Path(env["PATH"].split(os.pathsep)[0]) / "arch"
    arch_fake.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, pathlib, sys\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['FAKE_LOG'], 'a', encoding='utf-8') as log:\n"
        "    log.write(json.dumps(args) + '\\n')\n"
        "rest = args[2:]\n"
        "def opt(name):\n"
        "    return rest[rest.index(name) + 1] if name in rest else None\n"
        "if rest[:1] == ['-c']:\n"
        "    if 'sysconfig' in rest[1]:\n"
        "        print(os.environ['FAKE_PLATLIB'])\n"
        "    elif ('older_releases_for' in rest[1] or 'bounded_releases_for' in rest[1]) and '_prune_unselected_probes' not in rest[1]:\n"
        "        print('v0.8.0-beta')\n"
        "    elif 'INTEL_MAC_MIN_RELEASE' in rest[1]:\n"
        "        sys.exit(1)\n"
        "    sys.exit(0)\n"
        "script = rest[0] if rest else ''\n"
        "if script.endswith('make_macos_dmg.py'):\n"
        "    pathlib.Path(opt('--out')).write_bytes(b'dmg')\n"
        "elif script.endswith('prepare_engine_payload.py'):\n"
        "    eout = pathlib.Path(opt('--output'))\n"
        f"    stem = {stem!r}\n"
        "    part = f'{stem}.engine.tar.gz.part-0001'\n"
        "    (eout / part).write_bytes(b'part')\n"
        "    manifest = {'unpacked_bytes': 10, 'parts': [{'filename': part}]}\n"
        "    (eout / f'{stem}.engine-payload.json').write_text(json.dumps(manifest))\n"
        "    (eout / f'{stem}.engine-update.json').write_text('{}')\n"
        "    (eout / f'{stem}.engine-files.json').write_text('{}')\n"
        "elif script.endswith('build_source_bundle.py'):\n"
        "    sout = pathlib.Path(opt('--output'))\n"
        "    sout.mkdir(parents=True, exist_ok=True)\n"
        "    (sout / 'manifest.json').write_text('{}')\n"
        "elif script.endswith('beta_update_signing.py'):\n"
        "    if rest[1] == 'sign':\n"
        "        pathlib.Path(rest[2] + '.sig').write_text('sig\\n')\n"
        "    elif rest[1] == 'merge-platform':\n"
        "        sys.exit(99)\n"
        "sys.exit(0)\n",
        encoding="utf-8",
    )
    arch_fake.chmod(0o755)
    ditto_seen = tmp_path / "ditto-src.txt"
    ditto_fake = Path(env["PATH"].split(os.pathsep)[0]) / "ditto"
    ditto_fake.write_text(
        f'#!/usr/bin/env bash\nset -euo pipefail\nif [[ "$1" != "-c" ]]; then echo "$1" >> "{ditto_seen}"; fi\n'
        + "\n".join(_FAKE_DITTO.splitlines()[2:])
        + "\n",
        encoding="utf-8",
    )
    ditto_fake.chmod(0o755)

    env["CARGO_TARGET_DIR"] = str(custom_target)
    env["FAKE_STOP_AT"] = "never.py"
    result = subprocess.run(
        ["bash", str(script), "--feed", str(feed)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert result.returncode == 99, result.stdout + result.stderr
    assert str(
        custom_target / "x86_64-apple-darwin/release/bundle/macos/LocalSR.app"
    ) in ditto_seen.read_text(encoding="utf-8")
    recorded_build_app = json.loads(build_app_args.read_text(encoding="utf-8"))
    assert recorded_build_app[recorded_build_app.index("--arch") + 1] == "x86_64"
    sums_lines = (out_dir / "SHA256SUMS-x86_64").read_text(encoding="utf-8").splitlines()
    parsed = verify_prepared.parse_checksums(sums_lines)
    assert f"{stem}.engine-chunks.pack-0001" in parsed
    assert f"{stem}.engine.tar.gz.part-0001" in parsed


def test_intel_release_script_prunes_shared_probe_cache_under_x86_64_only(
    tmp_path: Path,
) -> None:
    source = (SCRIPTS / "release_macos_intel.sh").read_text(encoding="utf-8")
    step_start = source.index('step "upgrade checks from older Intel releases"')
    step_end = source.index('step "corresponding source and notices (x86_64)"', step_start)
    upgrade_block = source[step_start:step_end]
    # Every non-dry-run Python invocation in the shared-cache upgrade block must run under
    # `arch -x86_64 "$X86_PY"` and pass `target_id="macos-x86_64-cpu"` so arm64 probes cached
    # by `release_macos_beta.sh` in `build/upgrade-probe-cache` are never deleted.
    assert 'arch -x86_64 "$X86_PY" -c' in upgrade_block
    assert 'target_id="macos-x86_64-cpu"' in upgrade_block
    assert "python3 -c 'import pathlib" not in upgrade_block
    assert "UPGRADE_DELTA_ARGS=(--fetch-delta-seed --test-engine-delta --btier-delta-fallback)" in (
        upgrade_block
    )
    assert "UPGRADE_DELTA_ARGS=(--fetch-delta-seed --test-engine-delta)" in upgrade_block

    if sys.platform != "win32":
        sys.path.insert(0, str(SCRIPTS))
        import upgrade_check

        feed = tmp_path / "beta.json"
        feed.write_text("{}", encoding="utf-8")
        base_env = {k: v for k, v in os.environ.items() if not k.startswith("LOCALSR_")}
        base_env["PYTHONPATH"] = str(ROOT / "src")
        bash_bin = "/bin/bash" if Path("/bin/bash").is_file() else "bash"

        # Default bounded dry-run under system bash (macOS Bash 3.2 set -u check)
        res_default = subprocess.run(
            [bash_bin, str(SCRIPTS / "release_macos_intel.sh"), "--dry-run", "--feed", str(feed)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=base_env,
            check=False,
        )
        assert res_default.returncode == 0, res_default.stdout + res_default.stderr
        assert "unbound variable" not in res_default.stderr
        assert "--btier-delta-fallback" in res_default.stdout
        assert "==> [dry-run] done" in res_default.stdout

        # Full-sweep escape hatch (`LOCALSR_ALL_OLDER_RELEASES=1`) under system bash
        full_env = dict(base_env, LOCALSR_ALL_OLDER_RELEASES="1")
        res_full = subprocess.run(
            [bash_bin, str(SCRIPTS / "release_macos_intel.sh"), "--dry-run", "--feed", str(feed)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            env=full_env,
            check=False,
        )
        assert res_full.returncode == 0, res_full.stdout + res_full.stderr
        assert "unbound variable" not in res_full.stderr
        assert "--btier-delta-fallback" not in res_full.stdout
        assert "==> [dry-run] done" in res_full.stdout
        expected_full_tags = upgrade_check.selected_releases_for(
            "macos-x86_64-cpu",
            candidate_version=upgrade_check.version(),
            all_older_releases=True,
        )
        assert expected_full_tags
        for tag in expected_full_tags:
            assert f"--from {tag}" in res_full.stdout
