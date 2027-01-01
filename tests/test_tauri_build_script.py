from __future__ import annotations

import importlib.metadata
import importlib.util
import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
# The build script imports its siblings, as it does when run directly.
sys.path.insert(0, str(ROOT / "scripts"))
SPEC = importlib.util.spec_from_file_location(
    "build_tauri_preview", ROOT / "scripts" / "build_tauri_preview.py"
)
assert SPEC and SPEC.loader
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)
import previous_engine_files as engine_history  # noqa: E402


def test_keeps_an_environment_that_already_exposes_cargo(monkeypatch) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join(["/toolchain/bin", "/usr/bin"]))
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name, path=None: "/toolchain/bin/cargo" if name == "cargo" else None,
    )

    environment = build.rust_build_environment()

    assert environment["PATH"].split(os.pathsep)[0] == "/toolchain/bin"


def test_resolves_cargo_through_rustup_for_noninteractive_builds(
    monkeypatch, tmp_path: Path
) -> None:
    cargo = tmp_path / "toolchain" / "bin" / "cargo"
    cargo.parent.mkdir(parents=True)
    cargo.touch()
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name, path=None: "/usr/bin/rustup" if name == "rustup" else None,
    )
    invocation: list[str] = []

    def fake_run(command, **_kwargs):
        invocation.extend(command)
        return SimpleNamespace(stdout=f"{cargo}\n")

    monkeypatch.setattr(build.subprocess, "run", fake_run)

    environment = build.rust_build_environment()

    assert invocation == ["/usr/bin/rustup", "which", "cargo"]
    assert environment["PATH"].split(os.pathsep)[0] == str(cargo.parent)


def test_exposes_private_worker_libraries_only_to_linux_packager(
    monkeypatch, tmp_path: Path
) -> None:
    engine = tmp_path / "engine"
    numpy_libraries = engine / "_internal" / "numpy.libs"
    torch_libraries = engine / "_internal" / "torch" / "lib"
    numpy_libraries.mkdir(parents=True)
    torch_libraries.mkdir(parents=True)
    (numpy_libraries / "libquadmath-private.so.0").touch()
    (torch_libraries / "libtorch_cpu.so").touch()
    (engine / "README.txt").touch()

    monkeypatch.setattr(build, "ENGINE_DIR", engine)
    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/system/libraries")
    monkeypatch.setattr(
        build,
        "rust_build_environment",
        lambda: {
            "PATH": "/toolchain/bin",
            "LD_LIBRARY_PATH": "/system/libraries",
        },
    )

    environment = build.tauri_build_environment()
    library_path = environment["LD_LIBRARY_PATH"].split(os.pathsep)

    assert library_path == [
        str(numpy_libraries),
        str(torch_libraries),
        "/system/libraries",
    ]
    assert "LDAI_COMP" not in environment
    assert "APPIMAGE_COMP" not in environment


def test_does_not_change_library_lookup_outside_linux(monkeypatch, tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    engine.mkdir()
    (engine / "libworker.so").touch()
    base_environment = {"PATH": "/toolchain/bin"}

    monkeypatch.setattr(build, "ENGINE_DIR", engine)
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.setattr(build, "rust_build_environment", lambda: base_environment.copy())

    assert build.tauri_build_environment() == base_environment


@pytest.mark.skipif(
    sys.platform == "win32",
    reason="Linux packaging specific and requires POSIX symlink resolution",
)
def test_linuxdeploy_symlinks_private_rocm_soname_alias(monkeypatch, tmp_path: Path) -> None:
    engine = tmp_path / "engine"
    torch_libraries = engine / "_internal" / "torch" / "lib"
    torch_libraries.mkdir(parents=True)
    rocm_libraries = {
        target_name: alias
        for alias, target_name in build.LINUXDEPLOY_PRIVATE_LIBRARY_ALIASES.items()
    }
    assert "libhipblas.so" in rocm_libraries
    assert rocm_libraries["libhipblas.so"] == "libhipblas.so.3"
    for library_name in rocm_libraries:
        (torch_libraries / library_name).touch()
    system_lib = tmp_path / "usr-local-lib"
    system_lib.mkdir()
    build_root = tmp_path / "build"
    commands: list[list[str]] = []

    def fake_run(command, **_kwargs):
        commands.append(command)
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build, "ENGINE_DIR", engine)
    monkeypatch.setattr(build, "BUILD_ROOT", build_root)
    monkeypatch.setattr(build, "LINUXDEPLOY_SYSTEM_LIB", system_lib)
    monkeypatch.setattr(build, "LINUXDEPLOY_DRIVER_LIBRARIES", ())
    monkeypatch.setattr(build.subprocess, "run", fake_run)

    created = build._symlink_engine_libs_for_linuxdeploy()

    for library_name, alias_name in rocm_libraries.items():
        rocm_library = torch_libraries / library_name
        direct_link = system_lib / library_name
        alias_link = system_lib / alias_name
        assert direct_link in created
        assert alias_link in created
        assert direct_link.resolve() == rocm_library
        assert alias_link.resolve() == rocm_library
    assert commands == [["sudo", "ldconfig"]]
    # Returning every link lets the caller clean up the isolated build host.
    for link in created:
        link.unlink()
    assert list(system_lib.iterdir()) == []
    assert all((torch_libraries / name).is_file() for name in rocm_libraries)


def test_resolves_windows_npm_command_wrapper(monkeypatch) -> None:
    npm = r"C:\toolcache\node\npm.cmd"
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name, path=None: npm if name == "npm" else None,
    )

    assert build.npm_executable() == npm


@pytest.mark.skipif(os.name == "nt" or not shutil.which("cc"), reason="native Unix launcher")
def test_linuxdeploy_launcher_passes_graphics_exclusions_and_restores_tool(
    monkeypatch, tmp_path: Path
) -> None:
    tool = tmp_path / ".cache/tauri/linuxdeploy-x86_64.AppImage"
    tool.parent.mkdir(parents=True)
    capture = tmp_path / "arguments.txt"
    original = "#!/bin/sh\nprintf '%s\\n' \"$@\" > " + shlex.quote(str(capture)) + "\n"
    tool.write_text(original)
    tool.chmod(0o755)
    monkeypatch.setattr(build.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build, "BUILD_ROOT", tmp_path / "build")
    monkeypatch.setenv("LOCALSR_LINUXDEPLOY_WRAPPER_LOG", str(tmp_path / "wrapper.log"))

    backup = build._wrap_linuxdeploy_for_appimage()
    try:
        subprocess.run(
            [
                str(tool),
                "--appimage-extract-and-run",
                "--appdir",
                "App Dir",
                "--output",
                "appimage",
            ],
            check=True,
        )
        arguments = capture.read_text().splitlines()
        assert arguments[0] == "--appimage-extract-and-run"
        assert arguments[-4:] == ["--appdir", "App Dir", "--output", "appimage"]
        assert "--exclude-library=libwayland-client.so.0" in arguments
        assert "--exclude-library=libwayland-egl.so.1" in arguments
        assert "--exclude-library=libcuda.so.1" in arguments
        assert "--exclude-library=libnvidia-ml.so.1" in arguments
        assert len(arguments) == len(set(arguments))
    finally:
        build._restore_linuxdeploy_wrapper(backup)
    assert tool.read_text() == original
    assert not backup.exists()


@pytest.mark.skipif(os.name == "nt" or not shutil.which("cc"), reason="native Unix launcher")
def test_linuxdeploy_removes_plugin_copied_host_libraries_before_packaging(
    monkeypatch, tmp_path: Path
) -> None:
    tool = tmp_path / ".cache/tauri/linuxdeploy-x86_64.AppImage"
    tool.parent.mkdir(parents=True)
    appdir = tmp_path / "App Dir"
    libs = appdir / "usr/lib"
    libs.mkdir(parents=True)
    (libs / "libkeep.so").write_text("application library")
    calls = tmp_path / "calls"
    original = "#!/bin/sh\n" + (
        "printf '%s\\n' \"$*\" >> " + shlex.quote(str(calls)) + "\n"
        'case " $* " in\n'
        " *' --plugin gstreamer '*) touch "
        + shlex.quote(str(libs / "libwayland-client.so.0"))
        + " ;;\n"
        " *' --output appimage '*) test ! -e "
        + shlex.quote(str(libs / "libwayland-client.so.0"))
        + " || exit 24 ;;\n"
        "esac\n"
    )
    tool.write_text(original)
    tool.chmod(0o755)
    monkeypatch.setattr(build.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build, "BUILD_ROOT", tmp_path / "build")
    monkeypatch.setenv("LOCALSR_LINUXDEPLOY_WRAPPER_LOG", str(tmp_path / "wrapper.log"))
    backup = build._wrap_linuxdeploy_for_appimage()
    try:
        subprocess.run(
            [
                str(tool),
                "--appimage-extract-and-run",
                "--appdir",
                str(appdir),
                "--plugin",
                "gstreamer",
                "--output",
                "appimage",
            ],
            check=True,
        )
        deploy, package = calls.read_text().splitlines()
        assert "--plugin gstreamer" in deploy and "--output" not in deploy
        assert "--output appimage" in package and "--plugin" not in package
        assert not (libs / "libwayland-client.so.0").exists()
        assert (libs / "libkeep.so").read_text() == "application library"
    finally:
        build._restore_linuxdeploy_wrapper(backup)
    assert tool.read_text() == original


def _playable_gstreamer(appdir: Path, plugins=None, hook: bool = True) -> None:
    """The GStreamer part of an AppDir as linuxdeploy-plugin-gstreamer leaves it."""
    plugin_dir = appdir / "usr" / "lib" / "gstreamer-1.0"
    plugin_dir.mkdir(parents=True, exist_ok=True)
    names = (
        [*build.LINUX_GSTREAMER_REQUIRED_PLUGINS, "videoconvert", "videoscale"]
        if plugins is None
        else plugins
    )
    for name in names:
        (plugin_dir / f"libgst{name}.so").write_text("plugin", encoding="utf-8")
    scanner = appdir / "usr" / "lib" / "gstreamer1.0" / "gstreamer-1.0" / "gst-plugin-scanner"
    scanner.parent.mkdir(parents=True, exist_ok=True)
    scanner.write_text("scanner", encoding="utf-8")
    hooks = appdir / "apprun-hooks"
    hooks.mkdir(exist_ok=True)
    apprun = "#!/bin/sh\n"
    if hook:
        (hooks / "linuxdeploy-plugin-gstreamer.sh").write_text("export X=1\n", encoding="utf-8")
        apprun += 'source "$this_dir"/apprun-hooks/"linuxdeploy-plugin-gstreamer.sh"\n'
    (appdir / "AppRun").write_text(apprun, encoding="utf-8")


def test_an_appdir_with_its_own_gstreamer_plugins_passes(tmp_path: Path) -> None:
    _playable_gstreamer(tmp_path)
    build.verify_linux_gstreamer_bundle(tmp_path)
    # GStreamer 1.22 and newer merge videoconvert and videoscale.
    newer = tmp_path / "newer"
    _playable_gstreamer(newer, [*build.LINUX_GSTREAMER_REQUIRED_PLUGINS, "videoconvertscale"])
    build.verify_linux_gstreamer_bundle(newer)


def test_an_appdir_with_gstreamer_core_but_no_plugins_fails(tmp_path: Path) -> None:
    # 0.6.0: WebKitGTK and libgstreamer were bundled without any plugin (issue #185).
    (tmp_path / "usr" / "lib").mkdir(parents=True)
    (tmp_path / "usr" / "lib" / "libgstreamer-1.0.so.0").write_text("core", encoding="utf-8")
    (tmp_path / "AppRun").write_text("#!/bin/sh\n", encoding="utf-8")
    with pytest.raises(SystemExit) as error:
        build.verify_linux_gstreamer_bundle(tmp_path)
    message = str(error.value)
    assert "playback" in message and "vpx" in message and "videoconvert" in message
    assert "gst-plugin-scanner" in message and "hook" in message


def test_an_appdir_without_the_gstreamer_hook_fails(tmp_path: Path) -> None:
    _playable_gstreamer(tmp_path, hook=False)
    with pytest.raises(SystemExit, match="hook"):
        build.verify_linux_gstreamer_bundle(tmp_path)
    missing_vpx = tmp_path / "no-vpx"
    _playable_gstreamer(
        missing_vpx,
        [n for n in build.LINUX_GSTREAMER_REQUIRED_PLUGINS if n != "vpx"] + ["videoconvert"],
    )
    with pytest.raises(SystemExit, match="vpx"):
        build.verify_linux_gstreamer_bundle(missing_vpx)


def test_repack_excludes_gst_ptp_helper_and_keeps_gst_plugin_scanner(
    monkeypatch, tmp_path: Path
) -> None:
    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    (appdir / "usr" / "lib" / "LocalSR" / "engine").mkdir(parents=True)
    _playable_gstreamer(appdir)
    ptp_helper = appdir / "usr" / "lib" / "gstreamer1.0" / "gstreamer-1.0" / "gst-ptp-helper"
    ptp_helper.write_bytes(b"\x7fELFptp-helper")
    scanner = appdir / "usr" / "lib" / "gstreamer1.0" / "gstreamer-1.0" / "gst-plugin-scanner"

    # verify_linux_gstreamer_bundle must fail closed if gst-ptp-helper is still present.
    with pytest.raises(SystemExit, match="gst-ptp-helper"):
        build.verify_linux_gstreamer_bundle(appdir)

    image = appimage_dir / "LocalSR.AppImage"
    runtime = b"ELF-runtime-prefix"
    image.write_bytes(runtime + b"hsqs-old-zstd-payload")

    def fake_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(runtime)}\n")
        if str(command[1]).endswith(("verify_codec_allowlist.py", "verify_appimage_gstreamer.py")):
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        Path(command[2]).write_bytes(b"hsqs-gzip-payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)

    repacked = build._repack_linux_appimages_with_system_mksquashfs(tmp_path / "bundle")

    assert repacked == [image]
    assert not ptp_helper.exists()
    assert scanner.is_file()


@pytest.mark.skipif(sys.platform == "win32", reason="Linux packaging specific")
def test_repacks_linux_appimage_payload_with_system_gzip(monkeypatch, tmp_path: Path) -> None:
    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    (appdir / "usr" / "lib" / "LocalSR" / "engine").mkdir(parents=True)
    _playable_gstreamer(appdir)
    image = appimage_dir / "LocalSR.AppImage"
    runtime = b"ELF-runtime-prefix"
    image.write_bytes(runtime + b"hsqs-old-zstd-payload")
    commands: list[list[str]] = []
    policy_checks: list[list[str]] = []
    playback_checks: list[list[str]] = []

    def fake_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(runtime)}\n")
        if str(command[1]).endswith("verify_codec_allowlist.py"):
            policy_checks.append(command)
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        if str(command[1]).endswith("verify_appimage_gstreamer.py"):
            playback_checks.append(command)
            return SimpleNamespace(returncode=0, stdout="played", stderr="")
        commands.append(command)
        Path(command[2]).write_bytes(b"hsqs-gzip-payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)

    repacked = build._repack_linux_appimages_with_system_mksquashfs(tmp_path / "bundle")

    assert repacked == [image]
    assert policy_checks and policy_checks[0][-2:] == ["--tree", str(appdir)]
    assert playback_checks and playback_checks[0][-2:] == ["--appdir", str(appdir)]
    assert image.read_bytes() == runtime + b"hsqs-gzip-payload"
    assert image.stat().st_mode & 0o111
    assert commands == [
        [
            "/usr/bin/mksquashfs",
            str(appdir),
            str(image) + ".localsr-repacked.squashfs",
            "-noappend",
            "-comp",
            "gzip",
            "-no-duplicates",
        ]
    ]


def test_worker_target_arch_matches_pyinstaller_names() -> None:
    assert build.worker_target_arch("aarch64-apple-darwin") == "arm64"
    assert build.worker_target_arch("x86_64-pc-windows-msvc") == "x86_64"
    assert build.worker_target_arch(None) is None


def _isolated_bundle_paths(monkeypatch, tmp_path: Path, *, torch_version: str = "2.13.0") -> Path:
    engine = tmp_path / "engine"
    engine.mkdir()
    for name, text in (
        ("LICENSE", "GNU AFFERO GENERAL PUBLIC LICENSE"),
        ("LICENSE-EXCEPTIONS", "section 7 terms"),
        ("THIRD_PARTY_NOTICES.md", "notices"),
        ("packaging/third-party/RUST_CRATES_NOTICES.md", "rust notices"),
    ):
        target = tmp_path / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    config = tmp_path / "bundle.json"
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setattr(build, "ENGINE_DIR", engine)
    monkeypatch.setattr(build, "CONFIG_PATH", config)
    installed_version = importlib.metadata.version

    def dependency_version(name):
        # Bundle-policy fixtures must be independent of the host's ML runtime.
        return torch_version if name == "torch" else installed_version(name)

    monkeypatch.setattr(importlib.metadata, "version", dependency_version)
    return config


def test_release_overlay_refuses_unsigned_macos(monkeypatch, tmp_path: Path) -> None:
    _isolated_bundle_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    monkeypatch.delenv("APPLE_CERTIFICATE", raising=False)

    with pytest.raises(SystemExit, match="signing and notarization"):
        build.write_bundle_overlay(require_signing=True)


def test_release_overlay_refuses_signed_but_unnotarized_macos(monkeypatch, tmp_path: Path) -> None:
    _isolated_bundle_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.setenv("APPLE_SIGNING_IDENTITY", "Developer ID Application: Example")
    for name in (
        "APPLE_ID",
        "APPLE_PASSWORD",
        "APPLE_TEAM_ID",
        "APPLE_API_KEY",
        "APPLE_API_ISSUER",
        "APPLE_API_KEY_PATH",
    ):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(SystemExit, match="signing and notarization"):
        build.write_bundle_overlay(require_signing=True)


@pytest.mark.parametrize(
    "torch_version,minimum",
    [("2.13.0", "14.0"), ("2.14.0", "14.0"), ("2.14.0+cpu", "14.0"), ("2.2.2", "14.0")],
)
def test_macos_overlay_preserves_the_runtime_deployment_floor(
    monkeypatch, tmp_path: Path, torch_version: str, minimum: str
) -> None:
    config = _isolated_bundle_paths(monkeypatch, tmp_path, torch_version=torch_version)
    monkeypatch.setattr(build.sys, "platform", "darwin")
    monkeypatch.setattr(build.platform, "machine", lambda: "arm64")
    monkeypatch.delenv("APPLE_SIGNING_IDENTITY", raising=False)
    monkeypatch.delenv("APPLE_CERTIFICATE", raising=False)

    build.write_bundle_overlay()

    base = json.loads((build.DESKTOP / "src-tauri" / "tauri.conf.json").read_text())
    overlay = json.loads(config.read_text())["bundle"]["macOS"]
    effective = {**base["bundle"]["macOS"], **overlay}
    assert effective["minimumSystemVersion"] == minimum
    assert effective["signingIdentity"] == "-"


def test_windows_release_overlay_configures_authenticode(monkeypatch, tmp_path: Path) -> None:
    config = _isolated_bundle_paths(monkeypatch, tmp_path)
    _write_engine_history(tmp_path, [])
    monkeypatch.setattr(build.sys, "platform", "win32")
    monkeypatch.setattr(build, "windows_host", lambda: True)
    monkeypatch.setenv("WINDOWS_CERTIFICATE_THUMBPRINT", "A1B2C3")
    monkeypatch.setenv("WINDOWS_TIMESTAMP_URL", "https://timestamp.example.test")

    build.write_bundle_overlay(require_signing=True)

    windows = json.loads(config.read_text(encoding="utf-8"))["bundle"]["windows"]
    assert windows == {
        "nsis": {"installerHooks": str(tmp_path / "windows-installer-hooks.nsh")},
        "certificateThumbprint": "A1B2C3",
        "digestAlgorithm": "sha256",
        "timestampUrl": "https://timestamp.example.test",
    }


def _write_engine_history(root: Path, paths: list[str]) -> None:
    history = root / "packaging" / "windows" / "previous-engine-files.txt"
    history.parent.mkdir(parents=True, exist_ok=True)
    history.write_text("# earlier releases\n" + "".join(f"{p}\n" for p in paths), encoding="utf-8")


def test_the_uninstaller_gets_only_files_earlier_releases_placed_that_this_one_does_not_ship() -> (
    None
):
    # 071 §1: an update writes the new engine over the old one and leaves what only the old
    # one had (0.6.4's onnxruntime-1.32.0.dist-info under 0.7.0). Windows ignores case, so a
    # path this engine ships in another case is its own, and a name that is a folder now
    # (or a file now) is not the old entry any more.
    previous = {
        "localsr-worker.exe",
        "_internal/onnxruntime-1.32.0.dist-info/RECORD",
        "_internal/onnxruntime-1.32.0.dist-info/licenses/LICENSE",
        "_internal/torch/lib/c10.dll",
        "_internal/old.pyd",
        "_internal/numpy",
        "_internal/cv2/data/haar.xml",
    }
    shipped = {
        "localsr-worker.exe",
        "_internal/Torch/lib/c10.dll",
        "_internal/numpy/core.pyd",
        "_internal/cv2/data",
        "_internal/onnxruntime-1.31.1.dist-info/RECORD",
    }

    files, folders = engine_history.previous_engine_entries(previous, shipped)

    assert files == [
        "_internal/old.pyd",
        "_internal/onnxruntime-1.32.0.dist-info/RECORD",
        "_internal/onnxruntime-1.32.0.dist-info/licenses/LICENSE",
    ]
    # Deepest first, so each folder is empty of the old files when its turn comes; never a
    # folder this engine still needs.
    assert folders == [
        "_internal/onnxruntime-1.32.0.dist-info/licenses",
        "_internal/onnxruntime-1.32.0.dist-info",
    ]


def test_a_windows_build_with_its_engine_inside_hands_its_uninstaller_what_earlier_releases_left(
    monkeypatch, tmp_path: Path
) -> None:
    config = _isolated_bundle_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(build.sys, "platform", "win32")
    for name in ("localsr-worker.exe", "_internal/onnxruntime-1.31.1.dist-info/RECORD"):
        (tmp_path / "engine" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "engine" / name).write_bytes(b"shipped")
    _write_engine_history(
        tmp_path,
        [
            "localsr-worker.exe",
            "_internal/onnxruntime-1.31.1.dist-info/RECORD",
            "_internal/onnxruntime-1.32.0.dist-info/RECORD",
            "_internal/old.dll",
            "_internal/pkg/$data.bin",
            "_internal/pkg/sub/more.bin",
        ],
    )

    build.write_bundle_overlay()

    hooks = Path(json.loads(config.read_text())["bundle"]["windows"]["nsis"]["installerHooks"])
    text = hooks.read_text(encoding="utf-8-sig")
    # The edition's own hooks stay, and the list is added to them.
    assert f'!include "{tmp_path / "packaging" / "windows" / "installer.nsh"}"' in text
    body = text.split("!macro LOCALSR_PREVIOUS_ENGINE_ENTRIES", 1)[1].split("!macroend", 1)[0]
    entries = [line.strip() for line in body.strip().splitlines()]

    def remove(path: str, folder: str) -> list[str]:
        return [f'Push "{path}"', f'Push "{folder}"', "Call un.DeletePreviousEngineEntry"]

    assert entries == [
        # In a folder this engine has: always looked at.
        *remove("engine\\_internal\\old.dll", "0"),
        # A folder only earlier engines had: its files, then it, only if it is there.
        '${If} ${FileExists} "$INSTDIR\\engine\\_internal\\onnxruntime-1.32.0.dist-info\\*.*"',
        *remove("engine\\_internal\\onnxruntime-1.32.0.dist-info\\RECORD", "0"),
        *remove("engine\\_internal\\onnxruntime-1.32.0.dist-info", "1"),
        "${EndIf}",
        # NSIS reads "$" as a variable; "$$" is the character itself.
        '${If} ${FileExists} "$INSTDIR\\engine\\_internal\\pkg\\*.*"',
        *remove("engine\\_internal\\pkg\\$$data.bin", "0"),
        *remove("engine\\_internal\\pkg\\sub\\more.bin", "0"),
        *remove("engine\\_internal\\pkg\\sub", "1"),
        *remove("engine\\_internal\\pkg", "1"),
        "${EndIf}",
        # 0.7.x shipped the engine-chunks release tool next to LocalSR.exe; 0.8.0 does not, so
        # after an update from 0.7.x the uninstall left it (Windows CI, 0.6.4 -> 0.7.0 -> 0.8.0).
        *remove("engine-chunks.exe", "0"),
    ]


def test_the_engine_history_names_what_0_6_4_left_in_an_updated_0_7_0_install() -> None:
    # The laptop test of 12-07: after 0.6.4 -> 0.7.0 these files blocked every uninstall.
    history = engine_history.read_list()
    left = "_internal/onnxruntime-1.32.0.dist-info/"
    for name in (
        "entry_points.txt",
        "INSTALLER",
        "METADATA",
        "RECORD",
        "REQUESTED",
        "top_level.txt",
        "WHEEL",
    ):
        assert left + name in history
    # What the CUDA installer writes into the engine folder itself.
    assert "localsr-engine-id.txt" in history


def test_nsis_uninstall_removes_what_earlier_releases_left_and_keeps_what_none_placed() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Section Uninstall")
    uninstall = template[start : template.index("SectionEnd", start)]
    everyone = uninstall.split("Delete the app directory and its content from disk", 1)[1].split(
        "Verify engine, binary, resource, and directory cleanup", 1
    )[0]
    just_me = uninstall.split("Remove auxiliary files, resources, binaries", 1)[1].split(
        'Delete "$INSTDIR\\${MAINBINARYNAME}.exe"', 1
    )[0]
    for branch in (everyone, just_me):
        # After this release's own files, before its folders: the folders they leave must be
        # empty of everything an installer placed when their turn comes.
        own = branch.index("{{#each binaries}}")
        previous = branch.index("Call un.RemovePreviousEngineEntries")
        folders = branch.index("{{#each resources_ancestors}}")
        assert own < previous < folders
        assert "!ifmacrodef LOCALSR_PREVIOUS_ENGINE_ENTRIES" in branch[own:previous]

    # Every old entry goes through a pinned $INSTDIR handle that is a folder, not a link.
    pinned = just_me[: just_me.index("Call un.RemovePreviousEngineEntries")]
    assert "CreateFileW(w r1, i 0x00100081, i 3, p 0, i 3, i 0x02200000, p 0)" in pinned
    assert "StrCpy $UninstallRootHandle $0" in pinned
    remove = template.index("Function un.DeletePreviousEngineEntry")
    remove_body = template[remove : template.index("FunctionEnd", remove)]
    assert "Push $UninstallRootHandle" in remove_body
    assert "Call un.DeleteRelativeInRoot" in remove_body
    # Not part of this release: an old entry that cannot go never fails the uninstall.
    assert "UninstallCleanupFailed" not in remove_body
    assert not [
        line for line in template.splitlines() if line.strip().lower().startswith("rmdir /r")
    ]
    assert "RemoveDirNoReparse" not in (ROOT / "packaging/windows/installer.nsh").read_text()

    # A "Just me" folder that still holds a file no installer placed (the user's, or one
    # from a release the list misses) stays, as in "Everyone"; only an empty folder that
    # cannot be removed fails the uninstall.
    folder_loop = just_me[just_me.index("{{#each resources_ancestors}}") :]
    folder_loop = folder_loop[: folder_loop.index("{{/each}}")]
    assert '${FileExists} "$INSTDIR\\\\{{this}}\\*.*"' not in folder_loop
    assert '${DirState} "$INSTDIR\\\\{{this}}" $R0' in folder_loop
    assert "${If} $R0 = 0" in folder_loop


def test_linux_tauri_environments_use_isolated_runner_temp() -> None:
    workflow = (ROOT / ".github" / "workflows" / "tauri-preview.yml").read_text(encoding="utf-8")

    assert workflow.count('ROOT="$RUNNER_TEMP/localsr-tauri/') == 2
    assert workflow.count('VENV="$ROOT/venv"') == 2
    assert workflow.count('python -m venv "$VENV"') == 2
    assert workflow.count('export TMPDIR="$ROOT/tmp"') == 2
    assert 'PIP_NO_CACHE_DIR: "1"' in workflow
    assert "/ci-scratch" not in workflow


def test_windows_tauri_environments_bound_paths_and_native_failures() -> None:
    workflow = (ROOT / ".github" / "workflows" / "tauri-preview.yml").read_text(encoding="utf-8")

    assert 'Join-Path $env:RUNNER_TEMP "lsr-verify"' in workflow
    assert 'Join-Path $env:RUNNER_TEMP "lsr-package"' in workflow
    assert workflow.count("-Name 'LongPathsEnabled' -Value 1") == 2
    assert workflow.count("python -m venv $venv") == 2
    assert workflow.count('"TEMP=$tmp"') == 2
    assert workflow.count('"TMP=$tmp"') == 2
    assert workflow.count("if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }") == 5
    assert "Remove-Item -LiteralPath $env:LOCALSR_PREVIEW_ROOT" not in workflow


def test_removes_engine_library_copies_the_app_does_not_need(tmp_path, monkeypatch) -> None:
    appdir = tmp_path / "LocalSR.AppDir"
    lib = appdir / "usr" / "lib"
    engine = lib / "LocalSR" / "engine" / "_internal"
    # path relative to the AppDir: (SONAME, NEEDED)
    elves = {
        "usr/lib/LocalSR/engine/_internal/torch/lib/libtorch_rocshmem.so": (
            "libtorch_rocshmem.so",
            {"libnuma.so.1"},
        ),
        "usr/lib/LocalSR/engine/_internal/torch/lib/libnuma.so.1": ("libnuma.so.1", set()),
        "usr/lib/LocalSR/engine/_internal/torch/lib/libhsa-runtime64.so": (
            "libhsa-runtime64.so.1",
            set(),
        ),
        "usr/lib/LocalSR/engine/_internal/libz.so.1": ("libz.so.1", set()),
        "usr/lib/LocalSR/engine/_internal/libpng16.so.16": ("libpng16.so.16", {"libz.so.1"}),
        "usr/bin/localsr": (None, {"libwebkit.so.0", "libz.so.1"}),
        "usr/lib/libwebkit.so.0": ("libwebkit.so.0", {"libpng16.so.16"}),
        # linuxdeploy's copies of engine libraries, one under the versioned alias name
        "usr/lib/libtorch_rocshmem.so": ("libtorch_rocshmem.so", {"libnuma.so.1"}),
        "usr/lib/libnuma.so.1": ("libnuma.so.1", set()),
        "usr/lib/libhsa-runtime64.so.1": ("libhsa-runtime64.so.1", set()),
        "usr/lib/libz.so.1": ("libz.so.1", set()),
        "usr/lib/libpng16.so.16": ("libpng16.so.16", {"libz.so.1"}),
    }
    for relative in elves:
        path = appdir / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"\x7fELF" + bytes(12))
    (lib / "gdk-pixbuf-2.0").mkdir()
    (lib / "gdk-pixbuf-2.0" / "loaders.cache").write_text("not an ELF file\n")
    assert engine.is_dir()

    def dynamic(path: Path) -> tuple[str | None, set[str]]:
        return elves[path.relative_to(appdir).as_posix()]

    monkeypatch.setattr(build, "_elf_dynamic", dynamic)
    removed = build.remove_engine_library_copies(appdir)

    assert sorted(path.name for path in removed) == [
        "libhsa-runtime64.so.1",
        "libnuma.so.1",
        "libtorch_rocshmem.so",
    ]
    # the app needs libz directly and libpng through libwebkit
    assert (lib / "libz.so.1").exists() and (lib / "libpng16.so.16").exists()
    assert (lib / "libwebkit.so.0").exists()
    assert (engine / "torch" / "lib" / "libtorch_rocshmem.so").exists()


def test_engine_library_copies_need_exactly_one_engine(tmp_path) -> None:
    (tmp_path / "usr" / "lib").mkdir(parents=True)
    with pytest.raises(RuntimeError, match="expected one engine directory"):
        build.remove_engine_library_copies(tmp_path)


def test_a_managed_cuda_update_keeps_an_engine_without_proven_ownership() -> None:
    # Tauri's NSIS /UPDATE install skips the previous uninstaller, so its hook does not
    # remove $INSTDIR\engine; with the managed flag the updater's versioned engine is used
    # instead. The flag alone cannot establish ownership of the old directory.
    hook = (ROOT / "packaging/windows/engine-payload.nsh").read_text(encoding="utf-8")
    managed = hook.split('${If} $LocalSREngineManaged == "1"', 1)[1].split("${Else}", 1)[0]
    assert "RMDir" not in managed
    # Without the flag (a download from the website) the parts beside it are installed.
    unmanaged = hook.split("${Else}", 1)[1]
    assert "--install-engine" in unmanaged


def test_round2_recovery_uses_the_systemd_restart_path() -> None:
    source = (ROOT / "desktop/src-tauri/src/updates.rs").read_text()
    recovery = source.split("pub fn recover_interrupted_update()", 1)[1].split(
        "fn running_appimage", 1
    )[0]
    assert "restart_service(" in recovery
    assert "restart_service(" in source.split("fn restart_application", 1)[1]


def test_nsis_installer_uses_localsr_icons() -> None:
    config_path = ROOT / "desktop/src-tauri/tauri.conf.json"
    config = json.loads(config_path.read_text(encoding="utf-8"))
    nsis = config["bundle"]["windows"]["nsis"]
    for name in ("installerIcon", "uninstallerIcon"):
        assert (config_path.parent / nsis[name]).resolve() == ROOT / "packaging/icons/LocalSR.ico"
        assert (config_path.parent / nsis[name]).is_file()


def test_nsis_editions_offer_both_modes_with_per_user_default_and_preserve_install_dir() -> None:
    config_path = ROOT / "desktop/src-tauri/tauri.conf.json"
    nsis = json.loads(config_path.read_text(encoding="utf-8"))["bundle"]["windows"]["nsis"]
    assert nsis["installMode"] == "both"
    template_path = (config_path.parent / nsis["template"]).resolve()
    assert template_path == ROOT / "packaging/windows/installer.nsi"
    template = template_path.read_text(encoding="utf-8")
    # Tauri's MultiUser.nsh replaces /D= and forces elevation upfront; the custom
    # template keeps RequestExecutionLevel user, elevates on demand, and preserves /D=.
    assert "MultiUser.nsh" not in template
    assert "RequestExecutionLevel user" in template
    assert "CustomInstallDir" in template
    assert 'StrCpy $InstallMode "CurrentUser"' in template
    assert "Page custom PageInstallMode PageLeaveInstallMode" in template
    assert "ShellExecuteExW" in template
    assert "QueryTokenElevation" in template
    assert "GetCommandLineW" in template
    assert "NtOpenFile" in template
    assert "GetFileInformationByHandleEx" in template
    assert "CheckAdminTargetChain" in template
    assert "un.DeleteRelativeInRoot" in template
    assert "SkipIfPassiveOrUpdate" in template
    assert "/AllUsers" in template
    assert "!insertmacro NSIS_HOOK_POSTINSTALL" in template
    assert "!insertmacro NSIS_HOOK_PREUNINSTALL" in template
    assert "!insertmacro NSIS_HOOK_POSTUNINSTALL" in template
    for hook in (
        config_path.parent / nsis["installerHooks"],
        ROOT / "packaging/windows/engine-payload.nsh",
    ):
        text = hook.read_text(encoding="utf-8")
        assert '!include "${__FILEDIR__}\\common.nsh"' in text


def test_nsis_everyone_uninstall_clears_a_read_only_file_before_deleting_it() -> None:
    # FileDispositionInfo refuses a read-only file, so an "Everyone" uninstall that walks
    # pinned handles must clear the flag through the same handle (opened with
    # FILE_WRITE_ATTRIBUTES) first, or it stops with exit 2 and leaves the app installed.
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Function un.DeleteRelativeInRoot")
    body = template[start : template.index("FunctionEnd", start)]
    assert "NtOpenFile(*p .r9, i 0x00110181," in body
    assert "NtOpenFile(*p .r9, i 0x00110180," in body
    clear = body.index("SetFileInformationByHandle(p r9, i 0, p R4, i 40)")
    delete = body.index("SetFileInformationByHandle(p r9, i 4, p R4, i 1)")
    assert clear < delete


def test_nsis_in_place_uninstaller_leaves_itself_to_its_caller() -> None:
    # NSIS holds its own running image open without FILE_SHARE_DELETE, so renaming the
    # in-place uninstaller always failed with a sharing violation and every "Everyone"
    # uninstall ended with exit 2. Only the /ELEVATED worker queues itself for deletion at
    # restart; any other in-place caller deletes uninstall.exe after it exits.
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    assert ".uninstall-old-$0-$1.exe" not in template
    start = template.index("can neither delete nor rename itself")
    branch = template[start : template.index("${EndIf}", start)]
    # Nothing is queued for deletion at restart: that would delete a reinstall's uninstall.exe.
    assert "MoveFileExW" not in branch
    assert "MoveFileExW(w r2, p 0, i 4)" not in template
    assert 'Delete "$4\\uninstall.exe"' in template


def test_nsis_shows_version_launch_and_optional_appdata_removal() -> None:
    config_path = ROOT / "desktop/src-tauri/tauri.conf.json"
    nsis = json.loads(config_path.read_text(encoding="utf-8"))["bundle"]["windows"]["nsis"]
    assert nsis["languages"] == ["English"]
    english_path = (config_path.parent / nsis["customLanguageFiles"]["English"]).resolve()
    assert english_path == ROOT / "packaging/windows/English.nsh"
    english = english_path.read_text(encoding="utf-8")
    assert "{{product_name}}" not in english
    assert (
        'LangString deleteAppData ${LANG_ENGLISH} "Remove downloaded models and settings"'
        in english
    )
    for key in (
        "installModeTitle",
        "installModeSubtitle",
        "installModeTop",
        "installModeCurrentUser",
        "installModeAllUsers",
    ):
        assert f"LangString {key} ${{LANG_ENGLISH}}" in english
    assert "Just me" in english
    assert "Everyone on this computer" in english

    common = (ROOT / "packaging/windows/common.nsh").read_text(encoding="utf-8")
    assert 'MUI_WELCOMEPAGE_TITLE "Welcome to ${PRODUCTNAME} ${VERSION} Setup"' in common
    assert 'MUI_FINISHPAGE_TITLE "Completing ${PRODUCTNAME} ${VERSION} Setup"' in common
    assert 'MUI_FINISHPAGE_RUN_TEXT "Launch ${PRODUCTNAME}"' in common
    assert "MUI_UNCONFIRMPAGE_TEXT_TOP" in common
    assert "${VERSION}" in common
    assert "!macro NSIS_HOOK_POSTUNINSTALL" in common
    assert "$UpdateMode <> 1" in common
    assert '$InstallMode == "CurrentUser"' in common
    assert "RMDir /r" not in common


def test_nsis_update_preserves_custom_install_dir_and_uninstall_cleans_appdata_caches() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    assert "GetFullPathNameW" in template
    assert "GetLongPathNameW" in template
    assert "GetFileInformationByHandle" in template
    assert "GetNamedSecurityInfoW" in template
    assert "WriteUpdateCompletedMarker" in template
    assert "un.RemoveDirNoReparse" in template
    assert "ResolveEngineManagedFlag" in template

    on_init = template.split("Function .onInit", 1)[1].split("FunctionEnd", 1)[0]
    assert "ReadLiveHkcuDir" in on_init
    assert "ReadLiveHklmDir" in on_init
    assert "DirsHaveSameIdentity" in on_init
    assert "IsAdminControlledDir" in on_init
    assert "ambiguousUpdateInstall" in on_init
    assert "unregisteredUpdateDir" in on_init
    assert "adminUpdateDirWritable" in on_init

    relaunch = template.split("Function BuildAllUsersRelaunchArgs", 1)[1].split("FunctionEnd", 1)[0]
    assert '"/LOCALSR_UPDATE_TOKEN="' in relaunch
    assert '"/ARGS"' not in relaunch
    assert "ResolveEngineManagedFlag" in relaunch

    on_success = template.split("Function .onInstSuccess", 1)[1].split("FunctionEnd", 1)[0]
    assert 'RunAsUser "$INSTDIR\\${MAINBINARYNAME}.exe" ""' in on_success
    assert "Pop $0" in on_success
    assert "relaunchFailed" in on_success
    assert "SetErrorLevel 3" in on_success

    un_init = template.split("Function un.onInit", 1)[1].split("FunctionEnd", 1)[0]
    assert "UninstallerElevated" in un_init
    assert "un.DirsHaveSameIdentity" in un_init
    assert "unregisteredUninstallDir" in un_init

    assert ".update-completed" in template
    assert "version:${VERSION}" in template
    assert "--uninstall-cleanup" in template
    assert "--keep-shared" in template
    assert "--delete-app-data" in template
    assert "$UninstallerElevated <> 1" in template
    assert 'RmDir /r "$LOCALAPPDATA' not in template
    assert 'RmDir /r "$APPDATA' not in template

    payload = (ROOT / "packaging/windows/engine-payload.nsh").read_text(encoding="utf-8")
    assert "NSIS_HOOK_PREINSTALL" in payload
    assert "ResolveEngineManagedFlag" in payload
    assert "legacyUpdateArgsTruncated" in payload
    assert "un.RemoveDirNoReparse" not in payload
    assert "RMDir /r" not in payload


def test_every_package_carries_the_licence_its_exceptions_and_the_notices(
    monkeypatch, tmp_path: Path
) -> None:
    config = _isolated_bundle_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(build.sys, "platform", "linux")

    build.write_bundle_overlay()

    resources = json.loads(config.read_text(encoding="utf-8"))["bundle"]["resources"]
    for name in ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"):
        assert resources[(tmp_path / name).as_posix()] == name
    assert (
        resources[(tmp_path / "packaging/third-party/RUST_CRATES_NOTICES.md").as_posix()]
        == "RUST_CRATES_NOTICES.md"
    )

    (tmp_path / "packaging/third-party/RUST_CRATES_NOTICES.md").unlink()
    with pytest.raises(SystemExit, match="RUST_CRATES_NOTICES.md"):
        build.write_bundle_overlay()


def test_cuda_overlay_keeps_payload_hook(monkeypatch, tmp_path: Path) -> None:
    config = _isolated_bundle_paths(monkeypatch, tmp_path)
    _write_engine_history(tmp_path, [])
    monkeypatch.setattr(build.sys, "platform", "win32")
    payload = tmp_path / "engine-payload.json"
    payload.write_text("{}", encoding="utf-8")

    build.write_bundle_overlay(payload=payload)

    bundle = json.loads(config.read_text(encoding="utf-8"))["bundle"]
    hooks = Path(bundle["windows"]["nsis"]["installerHooks"])
    assert hooks == tmp_path / "windows-installer-hooks.nsh"
    assert f'!include "{build.ROOT / "packaging/windows/engine-payload.nsh"}"' in hooks.read_text(
        encoding="utf-8-sig"
    )
    assert bundle["resources"][payload.as_posix()] == "engine-payload.json"


def test_terminal_libraries_stay_with_the_host(tmp_path: Path) -> None:
    # #203: a bundled ncurses older than the host's Mesa stack breaks Mesa and WebKit.
    for name in ("libncursesw.so.6", "libncurses.so.6", "libtinfo.so.6"):
        assert name in build.HOST_PROVIDED_LIBRARIES
    appdir = tmp_path / "App Dir"
    libs = appdir / "usr/lib/x86_64-linux-gnu"
    libs.mkdir(parents=True)
    for name in ("libncursesw.so.6", "libtinfo.so.6", "libkeep.so"):
        (libs / name).write_text("library")
    removed = build.remove_host_provided_libraries(appdir)
    assert sorted(path.name for path in removed) == ["libncursesw.so.6", "libtinfo.so.6"]
    assert (libs / "libkeep.so").exists()


def _minimal_elf64_runtime(*, upd_info_size: int = 1024) -> bytes:
    """Build a minimal little-endian ELF64 binary with an empty .upd_info section."""
    import struct

    shstrtab = b"\x00.upd_info\x00.shstrtab\x00"
    upd_offset = 64
    shstr_offset = upd_offset + upd_info_size
    sh_offset = (shstr_offset + len(shstrtab) + 7) & ~7
    padding = b"\x00" * (sh_offset - (shstr_offset + len(shstrtab)))

    ehdr = (
        b"\x7fELF\x02\x01\x01"
        + b"\x00" * 9
        + struct.pack(
            "<HHIQQQIHHHHHH",
            2,  # e_type = ET_EXEC
            62,  # e_machine = EM_X86_64
            1,  # e_version
            0,  # e_entry
            0,  # e_phoff
            sh_offset,  # e_shoff
            0,  # e_flags
            64,  # e_ehsize
            0,  # e_phentsize
            0,  # e_phnum
            64,  # e_shentsize
            3,  # e_shnum
            2,  # e_shstrndx
        )
    )
    shdr_null = struct.pack("<IIQQQQIIQQ", 0, 0, 0, 0, 0, 0, 0, 0, 0, 0)
    shdr_upd = struct.pack(
        "<IIQQQQIIQQ",
        1,  # ".upd_info"
        1,  # SHT_PROGBITS
        0,
        0,
        upd_offset,
        upd_info_size,
        0,
        0,
        1,
        0,
    )
    shdr_shstr = struct.pack(
        "<IIQQQQIIQQ",
        11,  # ".shstrtab"
        3,  # SHT_STRTAB
        0,
        0,
        shstr_offset,
        len(shstrtab),
        0,
        0,
        1,
        0,
    )
    return ehdr + (b"\x00" * upd_info_size) + shstrtab + padding + shdr_null + shdr_upd + shdr_shstr


def _parse_desktop_sections(text: str) -> dict[str, dict[str, str]]:
    sections: dict[str, dict[str, str]] = {}
    current: str | None = None
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("[") and line.endswith("]"):
            current = line[1:-1]
            sections.setdefault(current, {})
        elif current is not None and "=" in raw_line:
            key, value = raw_line.split("=", 1)
            sections[current][key.strip()] = value.strip()
    return sections


@pytest.mark.skipif(sys.platform == "win32", reason="Linux packaging specific")
def test_appimage_desktop_entry_receives_all_x_appimage_metadata_keys(
    monkeypatch, tmp_path: Path
) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "localsr"\nversion = "0.8.0-beta.42"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(build, "ROOT", tmp_path)

    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    (appdir / "usr" / "lib" / "LocalSR" / "engine").mkdir(parents=True)
    _playable_gstreamer(appdir)

    applications = appdir / "usr" / "share" / "applications"
    applications.mkdir(parents=True)
    desktop_target = applications / "LocalSR.desktop"
    desktop_target.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=LocalSR\n"
        "Exec=localsr-next\n"
        "Icon=localsr-next\n"
        "Categories=Graphics;\n"
        "\n"
        "[Desktop Action OpenOutputs]\n"
        "Name=Open Outputs\n"
        "Exec=localsr-next --open-outputs\n",
        encoding="utf-8",
    )
    (appdir / "LocalSR.desktop").symlink_to(Path("usr/share/applications/LocalSR.desktop"))

    image = appimage_dir / "LocalSR.AppImage"
    runtime = _minimal_elf64_runtime()
    image.write_bytes(runtime + b"hsqs-old-zstd-payload")

    def fake_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(runtime)}\n")
        if str(command[1]).endswith(("verify_codec_allowlist.py", "verify_appimage_gstreamer.py")):
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        Path(command[2]).write_bytes(b"hsqs-gzip-payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)
    monkeypatch.setenv("LOCALSR_UPDATE_BACKEND", "cuda")
    monkeypatch.setenv("LOCALSR_UPDATE_KIND", "native")

    build._repack_linux_appimages_with_system_mksquashfs(tmp_path / "bundle")

    for desktop_path in (appdir / "LocalSR.desktop", desktop_target):
        parsed = _parse_desktop_sections(desktop_path.read_text(encoding="utf-8"))
        entry = parsed["Desktop Entry"]
        assert entry["X-AppImage-Homepage"] == "https://localsr.com"
        assert entry["X-AppImage-Name"] == "LocalSR"
        assert entry["X-AppImage-Version"] == "0.8.0-beta.42"
        assert entry["X-AppImage-Arch"] == "x86_64"
        assert entry["X-AppImage-UpdateURL"] == "https://github.com/HerRei/local-upscale/releases"
        assert not any(
            key.startswith("X-AppImage-") for key in parsed["Desktop Action OpenOutputs"]
        )


@pytest.mark.skipif(sys.platform == "win32", reason="Linux packaging specific")
@pytest.mark.parametrize(
    ("backend", "expected_update_info"),
    [
        ("cpu", "gh-releases-zsync|HerRei|local-upscale|latest|*linux*cpu*.AppImage.zsync"),
        ("cuda", ""),
        ("rocm", ""),
    ],
)
def test_appimage_zsync_update_info_is_only_enabled_for_cpu_variant(
    monkeypatch, tmp_path: Path, backend: str, expected_update_info: str
) -> None:
    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    (appdir / "usr" / "lib" / "LocalSR" / "engine").mkdir(parents=True)
    _playable_gstreamer(appdir)
    desktop_dir = appdir / "usr" / "share" / "applications"
    desktop_dir.mkdir(parents=True)
    (desktop_dir / "LocalSR.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=LocalSR\nExec=localsr-next\n",
        encoding="utf-8",
    )

    image = appimage_dir / "LocalSR.AppImage"
    runtime = _minimal_elf64_runtime()
    image.write_bytes(runtime + b"hsqs-old-zstd-payload")

    def fake_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(runtime)}\n")
        if str(command[1]).endswith(("verify_codec_allowlist.py", "verify_appimage_gstreamer.py")):
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        Path(command[2]).write_bytes(b"hsqs-gzip-payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)
    monkeypatch.setenv("LOCALSR_UPDATE_BACKEND", backend)
    monkeypatch.setenv("LOCALSR_UPDATE_KIND", "native")

    expected_or_none = expected_update_info or None
    assert build.appimage_update_information() == expected_or_none

    build._repack_linux_appimages_with_system_mksquashfs(tmp_path / "bundle")

    raw_upd_info = build.read_appimage_update_information(image)
    assert raw_upd_info == expected_update_info
    assert image.read_bytes()[len(runtime) :] == b"hsqs-gzip-payload"

    workflow = (ROOT / ".github" / "workflows" / "linux-appimages.yml").read_text(encoding="utf-8")
    assert "zsyncmake" in workflow
    assert 'files+=("$pkg.zsync")' in workflow
    assert 'if [ "${{ matrix.backend }}" = CPU ]' in workflow


@pytest.mark.skipif(sys.platform == "win32", reason="Linux packaging specific")
def test_repack_embeds_verified_pinned_appimage_runtime_and_rejects_mismatch(
    monkeypatch, tmp_path: Path
) -> None:
    import hashlib  # noqa: PLC0415

    pinned_bytes = _minimal_elf64_runtime()
    pinned_sha = hashlib.sha256(pinned_bytes).hexdigest()
    pin_file = tmp_path / "appimage-runtime.json"
    pin_file.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "release_tag": "20251108",
                "commit": "dd6cebedcbddde9c82f89b011e8e1d40b6e43868",
                "binaries": {
                    "x86_64": {
                        "filename": "runtime-x86_64",
                        "url": "https://example.invalid/runtime-x86_64",
                        "sha256": pinned_sha,
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    local_runtime = tmp_path / "runtime-x86_64"
    local_runtime.write_bytes(pinned_bytes)
    monkeypatch.setenv("LOCALSR_APPIMAGE_RUNTIME_PATH", str(local_runtime))
    resolved = build.ensure_pinned_appimage_runtime("x86_64", pin_path=pin_file)
    assert resolved == local_runtime

    # Tampered runtime must fail SHA-256 verification.
    bad_runtime = tmp_path / "bad-runtime"
    bad_runtime.write_bytes(b"tampered")
    monkeypatch.setenv("LOCALSR_APPIMAGE_RUNTIME_PATH", str(bad_runtime))
    with pytest.raises(SystemExit, match="SHA-256 mismatch"):
        build.ensure_pinned_appimage_runtime("x86_64", pin_path=pin_file)

    # Repacking with runtime_path replaces Tauri's unpinned runtime prefix with the pinned bytes.
    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    (appdir / "usr" / "lib" / "LocalSR" / "engine").mkdir(parents=True)
    _playable_gstreamer(appdir)
    image = appimage_dir / "LocalSR.AppImage"
    image.write_bytes(b"UNPINNED-TAURI-RUNTIME" + b"hsqs-old-zstd-payload")

    def fake_run(command, **kwargs):
        if str(command[1]).endswith(("verify_codec_allowlist.py", "verify_appimage_gstreamer.py")):
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        Path(command[2]).write_bytes(b"hsqs-gzip-payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build.platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)
    monkeypatch.setenv("LOCALSR_UPDATE_BACKEND", "cpu")
    monkeypatch.setenv("LOCALSR_UPDATE_KIND", "native")

    build._repack_linux_appimages_with_system_mksquashfs(
        tmp_path / "bundle", runtime_path=local_runtime
    )
    assert build.read_appimage_update_information(image) == build.CPU_APPIMAGE_UPDATE_INFO
    assert image.read_bytes()[len(pinned_bytes) :] == b"hsqs-gzip-payload"


def _simulate_nsis_stack_ops(lines: list[str], regs: dict[str, str], stack: list[str]) -> None:
    """Run NSIS Push/Pop/Exch/StrCpy lines on a top-at-end stack."""
    for raw in lines:
        line = raw.split(";", 1)[0].strip()
        if not line:
            continue
        parts = line.split()
        op = parts[0]
        if op == "Push":
            arg = parts[1]
            stack.append(regs[arg] if arg.startswith("$") else arg.strip('"'))
        elif op == "Pop":
            regs[parts[1]] = stack.pop()
        elif op == "Exch":
            if len(parts) == 1:
                stack[-1], stack[-2] = stack[-2], stack[-1]
            elif parts[1].startswith("$"):
                reg = parts[1]
                stack[-1], regs[reg] = regs[reg], stack[-1]
            else:
                idx = int(parts[1])
                stack[-1], stack[-1 - idx] = stack[-1 - idx], stack[-1]
        elif op == "StrCpy":
            dst, src = parts[1], parts[2]
            regs[dst] = regs[src] if src.startswith("$") else src.strip('"')


def test_nsis_dirs_have_same_identity_preserves_caller_registers_and_stack() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Function ${UN}DirsHaveSameIdentity")
    body = template[start : template.index("FunctionEnd", start)].splitlines()[1:]
    prologue: list[str] = []
    for line in body:
        if line.strip().startswith("${If}"):
            break
        prologue.append(line)
    epilogue_start = next(
        i for i, line in enumerate(body) if line.strip().startswith("StrCpy $") and "$R1" in line
    )
    epilogue = body[epilogue_start:]

    regs = {f"${i}": f"orig_{i}" for i in range(10)} | {"$R0": "orig_R0", "$R1": "orig_R1"}
    stack = ["sentinel", "pathA", "pathB"]
    _simulate_nsis_stack_ops(prologue, regs, stack)
    assert regs["$0"] == "pathA"
    assert regs["$1"] == "pathB"
    regs["$R1"] = "1"
    _simulate_nsis_stack_ops(epilogue, regs, stack)

    assert stack == ["sentinel", "1"]
    assert regs["$0"] == "orig_0"
    assert regs["$1"] == "orig_1"
    for idx in range(2, 10):
        assert regs[f"${idx}"] == f"orig_{idx}"
    assert regs["$R0"] == "orig_R0"
    assert regs["$R1"] == "orig_R1"


def test_nsis_reinstall_handles_current_user_exit_4_and_checks_uninstall_cleanup() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Function PageLeaveReinstall")
    body = template[start : template.index("FunctionEnd", start)]
    assert '$InstallMode == "CurrentUser"' in body
    assert "$0 = 4" in body
    after_uninstall = body.split("once the uninstall succeeded", 1)[1]
    assert "ClearErrors" in after_uninstall
    assert 'Delete "$4\\uninstall.exe"' in after_uninstall
    assert "${Errors}" in after_uninstall
    assert '${DirState} "$4"' in after_uninstall


def test_nsis_read_only_clear_checks_hard_link_count_first() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Function un.DeleteRelativeInRoot")
    body = template[start : template.index("FunctionEnd", start)]
    link_query = body.index("GetFileInformationByHandle(p r9,")
    clear_ro = body.index("SetFileInformationByHandle(p r9, i 0, p R4, i 40)")
    assert link_query < clear_ro
    assert "${If} $R0 = 1" in body[link_query:clear_ro]


def test_nsis_elevated_settings_uninstall_launches_post_exit_cleanup_without_reboot_queue() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    assert "Function un.onUninstSuccess" in template
    assert "Function un.LaunchPostExitSelfCleanup" in template
    helper_start = template.index("Function un.LaunchPostExitSelfCleanup")
    helper_body = template[helper_start : template.index("FunctionEnd", helper_start)]
    assert "CreateProcessW" in helper_body
    assert "GetCurrentProcessId" in helper_body
    assert "LOCALSR_UNINST_PID" in helper_body
    assert "LOCALSR_UNINST_DIR" in helper_body
    assert "WaitForExit" in helper_body
    assert "MoveFileExW" not in helper_body
    # No MoveFileExW reboot queue for uninstall.exe itself.
    assert 'MoveFileExW(w "$INSTDIR\\uninstall.exe"' not in template


def test_nsis_directory_page_validates_install_root_and_elevates_on_demand() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    english = (ROOT / "packaging/windows/English.nsh").read_text(encoding="utf-8")

    # MUI_PAGE_CUSTOMFUNCTION_LEAVE must appear immediately before MUI_PAGE_DIRECTORY.
    dir_page = template.split("; 5. Choose install directory page", 1)[1].split(
        "!insertmacro MUI_PAGE_DIRECTORY", 1
    )[0]
    assert "!define MUI_PAGE_CUSTOMFUNCTION_PRE SkipIfPassiveOrUpdate" in dir_page
    assert "!define MUI_PAGE_CUSTOMFUNCTION_LEAVE PageLeaveDirectory" in dir_page

    start = template.index("Function PageLeaveDirectory")
    body = template[start : template.index("FunctionEnd", start)]
    assert "Call NormalizePath" in body
    assert "$(dirRootNotAllowed)" in body
    assert "Call IsAdminControlledInstallRoot" in body
    assert "$(dirAllUsersNeedsAdminFolder)" in body
    assert "Call CanCurrentUserWriteInstallRoot" in body
    assert "$(dirNeedsElevationPrompt)" in body
    assert "Call BuildAllUsersRelaunchArgs" in body
    assert "Call ElevateAndWait" in body
    assert "$(dirNotWritableCurrentUser)" in body

    for key in (
        "adminUninstallDirWritable",
        "launchFailed",
        "dirRootNotAllowed",
        "dirNeedsElevationPrompt",
        "dirNotWritableCurrentUser",
        "dirAllUsersNeedsAdminFolder",
        "mainBinaryMissingAfterCopy",
    ):
        assert f"LangString {key} ${{LANG_ENGLISH}}" in english


def test_nsis_can_current_user_write_install_root_preserves_registers_and_stack() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Function CanCurrentUserWriteInstallRoot")
    body_text = template[start : template.index("FunctionEnd", start)]

    assert "Call NormalizePath" in body_text
    assert "Call HasReparseAncestor" in body_text
    assert "GetCurrentProcessId" in body_text
    assert "GetTickCount" in body_text
    assert "0x04200100" in body_text
    assert "CloseHandle" in body_text
    assert "${If} $1 == $0" in body_text
    assert "CreateDirectoryW" in body_text
    assert "RemoveDirectoryW" in body_text
    assert "RMDir /r" not in body_text

    body = body_text.splitlines()[1:]
    prologue: list[str] = []
    for line in body:
        if line.strip().startswith("${If}"):
            break
        prologue.append(line)
    epilogue_start = next(
        i for i, line in enumerate(body) if line.strip().startswith("StrCpy $0 $4")
    )
    epilogue = body[epilogue_start:]

    regs = {f"${i}": f"orig_{i}" for i in range(8)}
    stack = ["sentinel", r"D:\LocalSR"]
    _simulate_nsis_stack_ops(prologue, regs, stack)
    assert regs["$0"] == r"D:\LocalSR"
    assert regs["$4"] == "0"
    for idx in (0, 1, 2, 3, 5, 6, 7):
        regs[f"${idx}"] = f"clobbered_{idx}"
    regs["$4"] = "1"
    _simulate_nsis_stack_ops(epilogue, regs, stack)

    assert stack == ["sentinel", "1"]
    for idx in range(8):
        assert regs[f"${idx}"] == f"orig_{idx}"


def test_nsis_install_section_checks_setoutpath_and_main_binary_and_run_main_binary_pops() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    install_start = template.index("\nSection Install\n")
    install_body = template[install_start : template.index("\nSectionEnd\n", install_start)]

    # SetOutPath $INSTDIR must be preceded by ClearErrors and checked for errors before File copy.
    set_out = install_body.index("SetOutPath $INSTDIR")
    before_set_out = install_body[:set_out].rstrip().splitlines()[-1].strip()
    assert before_set_out == "ClearErrors"
    after_set_out = install_body[set_out : install_body.index("NSIS_HOOK_PREINSTALL")]
    assert "${If} ${Errors}" in after_set_out
    assert "$(installWriteFailed)" in after_set_out

    # Main binary copy must verify the executable exists before continuing.
    copy_idx = install_body.index('File "${MAINBINARYSRCPATH}"')
    resources_idx = install_body.index("; Copy resources")
    copy_block = install_body[copy_idx:resources_idx]
    assert '${IfNot} ${FileExists} "$INSTDIR\\${MAINBINARYNAME}.exe"' in copy_block
    assert "$(mainBinaryMissingAfterCopy)" in copy_block

    # Finish-page RunMainBinary must guard on file existence and pop RunAsUser's return value.
    run_start = template.index("Function RunMainBinary")
    run_body = template[run_start : template.index("FunctionEnd", run_start)]
    assert '${If} ${FileExists} "$INSTDIR\\${MAINBINARYNAME}.exe"' in run_body
    assert "Pop $0" in run_body
    assert "$(relaunchFailed)" in run_body
    assert "$(launchFailed)" in run_body
    assert "$(mainBinaryMissingAfterCopy)" in run_body


def test_nsis_check_object_admin_only_handles_callback_and_object_aces_fail_closed() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    start = template.index("Function ${UN}CheckObjectAdminOnly")
    body = template[start : template.index("FunctionEnd", start)]

    # Allow ACEs (0) and callback allow ACEs (9) share Mask@4 and SidStart@8 and check applicability + Mask + SID.
    allow_branch = body.split("${If} $R0 = 0", 1)[1].split("${ElseIf} $R0 = 5", 1)[0]
    assert "${OrIf} $R0 = 9" in allow_branch
    assert "IntOp $R8 $R1 & 0x0B" in allow_branch
    assert "IntOp $R2 $R7 & $1" in allow_branch
    assert "IntPtrOp $R2 $9 + 8" in allow_branch
    assert "IsValidSid(p R2)" in allow_branch
    assert "GetLengthSid(p R2)" in allow_branch
    assert "Call ${UN}IsTrustedAdminSid" in allow_branch

    # Object allow ACEs (5, 11) check applicability first, skip read-only entries, and fail closed on write bits.
    obj_branch = body.split("${ElseIf} $R0 = 5", 1)[1].split("${ElseIf} $R0 = 1", 1)[0]
    assert "${OrIf} $R0 = 11" in obj_branch
    assert "IntOp $R8 $R1 & 0x0B" in obj_branch
    assert "IntOp $R2 $R7 & $1" in obj_branch
    assert 'StrCpy $R3 "0"' in obj_branch

    # Non-granting deny/audit/mandatory/attribute/filter ACE types are skipped; unknown types still fail closed.
    tail = body.split("${ElseIf} $R0 = 1", 1)[1]
    for ace_type in (6, 10, 12, 2, 7, 13, 15, 17, 18, 19, 20, 21):
        assert f"${{OrIf}} $R0 = {ace_type}" in tail
    unknown_branch = tail.split("${Else}", 1)[1]
    assert 'StrCpy $R3 "0"' in unknown_branch


def test_nsis_trusted_admin_sid_and_token_owner_preserve_registers_and_stack() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")

    assert "!if ${NSIS_PTR_SIZE} != 4" in template

    sid_start = template.index("Function ${UN}IsTrustedAdminSid")
    sid_text = template[sid_start : template.index("FunctionEnd", sid_start)]
    assert "IsValidSid(p r0)" in sid_text
    assert "IsWellKnownSid(p r0, i 26)" in sid_text
    assert "IsWellKnownSid(p r0, i 22)" in sid_text
    assert "LsaOpenPolicy(" in sid_text
    assert "LsaQueryInformationPolicy(p r3, i 5," in sid_text
    assert "LsaQueryInformationPolicy(p r3, i 3," in sid_text
    assert "CreateWellKnownSid(i 38, p r8," in sid_text
    assert "CreateWellKnownSid(i 41, p r8," in sid_text
    assert "CreateWellKnownSid(i 48, p r8," in sid_text
    assert "IsWellKnownSid(p r0, i 27)" not in sid_text
    assert "IsWellKnownSid(p r0, i 29)" not in sid_text
    assert '"S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464"' in sid_text
    assert '"S-1-5-80-"' not in sid_text
    assert "GetTokenInformation(" not in sid_text

    sid_lines = sid_text.splitlines()[1:]
    sid_prologue: list[str] = []
    for line in sid_lines:
        if line.strip().startswith("${If}"):
            break
        sid_prologue.append(line)
    sid_epilogue_start = next(
        i for i, line in enumerate(sid_lines) if line.strip().startswith("Pop $8")
    )
    sid_epilogue = sid_lines[sid_epilogue_start:]

    regs = {f"${i}": f"orig_{i}" for i in range(9)}
    stack = ["sentinel", "psid_ptr"]
    _simulate_nsis_stack_ops(sid_prologue, regs, stack)
    assert regs["$0"] == "psid_ptr"
    assert regs["$1"] == "0"
    for idx in range(1, 9):
        regs[f"${idx}"] = f"clobbered_{idx}"
    regs["$0"] = "1"
    _simulate_nsis_stack_ops(sid_epilogue, regs, stack)
    assert stack == ["sentinel", "1"]
    for idx in range(9):
        assert regs[f"${idx}"] == f"orig_{idx}"

    owner_start = template.index("Function ${UN}SetElevatedTokenOwnerToAdmins")
    owner_text = template[owner_start : template.index("FunctionEnd", owner_start)]
    assert "OpenProcessToken(p r0, i 0x0088," in owner_text
    assert "CreateWellKnownSid(i 26," in owner_text
    assert "SetTokenInformation(p r1, i 4," in owner_text
    assert "${NSIS_PTR_SIZE}" in owner_text

    owner_lines = owner_text.splitlines()[1:]
    owner_prologue: list[str] = []
    for line in owner_lines:
        if line.strip().startswith("System::Call"):
            break
        owner_prologue.append(line)
    owner_epilogue_start = next(
        i for i, line in enumerate(owner_lines) if line.strip().startswith("Pop $6")
    )
    owner_epilogue = owner_lines[owner_epilogue_start:]

    regs = {f"${i}": f"orig_{i}" for i in range(7)}
    stack = ["sentinel"]
    _simulate_nsis_stack_ops(owner_prologue, regs, stack)
    for idx in range(7):
        regs[f"${idx}"] = f"clobbered_{idx}"
    _simulate_nsis_stack_ops(owner_epilogue, regs, stack)
    assert stack == ["sentinel"]
    for idx in range(7):
        assert regs[f"${idx}"] == f"orig_{idx}"

    on_init = template.split("Function .onInit", 1)[1].split("FunctionEnd", 1)[0]
    un_init = template.split("Function un.onInit", 1)[1].split("FunctionEnd", 1)[0]
    assert "Call SetElevatedTokenOwnerToAdmins" in on_init
    assert "Call un.SetElevatedTokenOwnerToAdmins" in un_init

    english = (ROOT / "packaging/windows/English.nsh").read_text(encoding="utf-8")
    assert "LangString adminUpdateDirWritable ${LANG_ENGLISH}" in english
    assert "LangString adminInstallDirWritable ${LANG_ENGLISH}" in english
    assert "!macro FailAdminDirWritable" in template
    webview_start = template.index("\nSection WebView2\n")
    webview_body = template[webview_start : template.index("\nSectionEnd\n", webview_start)]
    assert "$(adminInstallDirWritable)" in webview_body
    assert "$(adminUpdateDirWritable)" not in webview_body


def test_cuda_uninstall_uses_release_list_instead_of_remove_dir_no_reparse(
    monkeypatch, tmp_path: Path
) -> None:
    hook = (ROOT / "packaging/windows/engine-payload.nsh").read_text(encoding="utf-8")
    assert "un.RemoveDirNoReparse" not in hook

    config = _isolated_bundle_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(build.sys, "platform", "win32")
    for name in ("localsr-worker.exe", "_internal/cudart64_12.dll"):
        (tmp_path / "engine" / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "engine" / name).write_bytes(b"cuda")
    _write_engine_history(tmp_path, ["_internal/old_cuda.dll"])
    payload = tmp_path / "engine-payload.json"
    payload.write_text("{}", encoding="utf-8")

    build.write_bundle_overlay(payload=payload)

    hooks = Path(json.loads(config.read_text())["bundle"]["windows"]["nsis"]["installerHooks"])
    text = hooks.read_text(encoding="utf-8-sig")
    assert f'!include "{tmp_path / "packaging" / "windows" / "engine-payload.nsh"}"' in text
    assert "!macro LOCALSR_PREVIOUS_ENGINE_ENTRIES" in text
    assert 'Push "engine\\localsr-worker.exe"' in text
    assert 'Push "engine\\localsr-engine-id.txt"' in text
    assert 'Push "engine\\_internal\\cudart64_12.dll"' in text
    assert 'Push "engine\\_internal\\old_cuda.dll"' in text
    assert 'Push "engine"' in text


def test_linux_appimage_overlay_omits_engine_while_deb_keeps_it(
    monkeypatch, tmp_path: Path
) -> None:
    config = _isolated_bundle_paths(monkeypatch, tmp_path)
    monkeypatch.setattr(build.sys, "platform", "linux")
    # The Windows licence page follows windows_host() (os.name), not sys.platform.
    monkeypatch.setattr(build, "windows_host", lambda: False)

    build.write_bundle_overlay(include_engine=False)
    appimage_resources = json.loads(config.read_text(encoding="utf-8"))["bundle"]["resources"]
    assert f"{(tmp_path / 'engine').as_posix()}/" not in appimage_resources
    assert set(appimage_resources.values()) == {
        "LICENSE",
        "LICENSE-EXCEPTIONS",
        "THIRD_PARTY_NOTICES.md",
        "RUST_CRATES_NOTICES.md",
    }

    build.write_bundle_overlay(include_engine=True)
    deb_resources = json.loads(config.read_text(encoding="utf-8"))["bundle"]["resources"]
    assert deb_resources[f"{(tmp_path / 'engine').as_posix()}/"] == "engine/"


@pytest.mark.skipif(sys.platform == "win32", reason="Linux packaging specific")
def test_repack_stages_untouched_engine_after_linuxdeploy_for_all_backends(
    monkeypatch, tmp_path: Path
) -> None:
    engine = tmp_path / "worker-dist" / "engine"
    torch_lib = engine / "_internal" / "torch" / "lib"
    cuda_lib = engine / "_internal" / "nvidia" / "cu13" / "lib"
    torch_lib.mkdir(parents=True)
    cuda_lib.mkdir(parents=True)
    (engine / "localsr-worker").write_bytes(b"\x7fELFworker")
    (engine / "localsr-worker").chmod(0o755)
    original_rocm = b"\x7fELFrocm-original-rpath"
    original_cuda = b"\x7fELFcuda-original-rpath"
    (torch_lib / "libamdhip64.so").write_bytes(original_rocm)
    (cuda_lib / "libcudart.so.13").write_bytes(original_cuda)

    appimage_dir = tmp_path / "bundle" / "appimage"
    appdir = appimage_dir / "LocalSR.AppDir"
    # Even if a multi-bundle build left a linuxdeploy-patched engine inside AppDir,
    # staging replaces it with the untouched engine_dir before packing.
    stale_rocm = appdir / "usr" / "lib" / "LocalSR" / "engine" / "_internal" / "torch" / "lib"
    stale_rocm.mkdir(parents=True)
    (stale_rocm / "libamdhip64.so").write_bytes(original_rocm + b"PATCHED-RPATH")
    _playable_gstreamer(appdir)
    image = appimage_dir / "LocalSR.AppImage"
    runtime = b"ELF-runtime-prefix"
    image.write_bytes(runtime + b"hsqs-old-zstd")

    def fake_run(command, **kwargs):
        if command[0] == str(image):
            return SimpleNamespace(returncode=0, stdout=f"{len(runtime)}\n")
        if str(command[1]).endswith(("verify_codec_allowlist.py", "verify_appimage_gstreamer.py")):
            return SimpleNamespace(returncode=0, stdout="PASS", stderr="")
        Path(command[2]).write_bytes(b"hsqs-gzip-payload")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build, "_elf_dynamic", lambda path: (None, set()))
    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/mksquashfs" if name == "mksquashfs" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)

    build._repack_linux_appimages_with_system_mksquashfs(tmp_path / "bundle", engine_dir=engine)

    staged = appdir / "usr" / "lib" / "LocalSR" / "engine"
    assert (staged / "localsr-worker").stat().st_mode & 0o111
    assert (staged / "_internal" / "torch" / "lib" / "libamdhip64.so").read_bytes() == original_rocm
    assert (
        staged / "_internal" / "nvidia" / "cu13" / "lib" / "libcudart.so.13"
    ).read_bytes() == original_cuda


def test_linux_deb_and_appimage_prune_gstreamer_plugins_with_same_allowlist(
    monkeypatch, tmp_path: Path
) -> None:
    assert "tauriasset" not in build.LINUX_GSTREAMER_PLUGIN_ALLOWLIST

    monkeypatch.setattr(build.sys, "platform", "linux")
    assert build._includes_linux_deb_bundle("deb")
    assert build._includes_linux_deb_bundle("appimage,deb")
    assert build._includes_linux_deb_bundle("all")
    assert build._includes_linux_deb_bundle(None)
    assert not build._includes_linux_deb_bundle("appimage")
    assert not build._includes_linux_deb_bundle("deb", no_bundle=True)

    # Case 1: typical Tauri 2.13 .deb carrying only libgsttauriasset.so (plus a forbidden plugin).
    deb_dir = tmp_path / "bundle" / "deb"
    deb_dir.mkdir(parents=True)
    deb_file = deb_dir / "LocalSR_0.8.0-beta_amd64.deb"
    deb_file.write_bytes(b"original-deb-bytes")

    repacked_trees: list[dict[str, object]] = []
    dpkg_commands: list[list[str]] = []

    def fake_run(command, **kwargs):
        if command[0] == "readelf":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        dpkg_commands.append(list(command))
        if command[1] == "-R":
            dest = Path(command[3])
            (dest / "DEBIAN").mkdir(parents=True, exist_ok=True)
            (dest / "DEBIAN" / "control").write_text("Package: local-sr\n", encoding="utf-8")
            (dest / "DEBIAN" / "md5sums").write_text(
                "11111111111111111111111111111111  usr/lib/LocalSR/gstreamer-1.0/libgsttauriasset.so\n"
                "22222222222222222222222222222222  usr/lib/LocalSR/gstreamer-1.0/libgstlibav.so\n"
                "33333333333333333333333333333333  usr/lib/LocalSR/engine/localsr-worker\n",
                encoding="utf-8",
            )
            plugin_dir = dest / "usr" / "lib" / "LocalSR" / "gstreamer-1.0"
            plugin_dir.mkdir(parents=True)
            (plugin_dir / "libgsttauriasset.so").write_bytes(b"\x7fELFtauriasset")
            (plugin_dir / "libgstlibav.so").write_bytes(b"\x7fELFlibav")
            worker = dest / "usr" / "lib" / "LocalSR" / "engine" / "localsr-worker"
            worker.parent.mkdir(parents=True)
            worker.write_bytes(b"\x7fELFworker")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if command[1:3] == ["--root-owner-group", "-b"]:
            src = Path(command[3])
            out = Path(command[4])
            repacked_trees.append(
                {
                    "files": sorted(
                        p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file()
                    ),
                    "gstreamer_dir_exists": (
                        src / "usr" / "lib" / "LocalSR" / "gstreamer-1.0"
                    ).exists(),
                    "md5sums": (src / "DEBIAN" / "md5sums").read_text(encoding="utf-8"),
                }
            )
            out.write_bytes(b"pruned-deb-bytes")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(
        build.shutil,
        "which",
        lambda name: "/usr/bin/dpkg-deb" if name == "dpkg-deb" else None,
    )
    monkeypatch.setattr(build.subprocess, "run", fake_run)

    pruned = build._prune_linux_deb_packages(tmp_path / "bundle")

    assert pruned == [deb_file]
    assert deb_file.read_bytes() == b"pruned-deb-bytes"
    assert len(repacked_trees) == 1
    assert repacked_trees[0]["files"] == [
        "DEBIAN/control",
        "DEBIAN/md5sums",
        "usr/lib/LocalSR/engine/localsr-worker",
    ]
    assert repacked_trees[0]["gstreamer_dir_exists"] is False
    assert repacked_trees[0]["md5sums"] == (
        "33333333333333333333333333333333  usr/lib/LocalSR/engine/localsr-worker\n"
    )
    assert dpkg_commands[0][:2] == ["/usr/bin/dpkg-deb", "-R"]
    assert dpkg_commands[1][:3] == ["/usr/bin/dpkg-deb", "--root-owner-group", "-b"]

    # Case 2: both AppImage and .deb enforce LINUX_GSTREAMER_PLUGIN_ALLOWLIST identically
    # (keeping allowlisted plugins and stripping non-allowlisted ones like libgsttauriasset.so).
    appdir = tmp_path / "LocalSR.AppDir"
    app_plugins = appdir / "usr" / "lib" / "gstreamer-1.0"
    app_plugins.mkdir(parents=True)
    (app_plugins / "libgstvpx.so").write_bytes(b"\x7fELFvpx")
    (app_plugins / "libgsttauriasset.so").write_bytes(b"\x7fELFtauriasset")
    app_removed = build.prune_patent_encumbered_media(appdir)
    assert [p.name for p in app_removed] == ["libgsttauriasset.so"]
    assert sorted(p.name for p in app_plugins.iterdir()) == ["libgstvpx.so"]

    mixed_trees: list[list[str]] = []

    def fake_run_mixed(command, **kwargs):
        if command[0] == "readelf":
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if command[1] == "-R":
            dest = Path(command[3])
            plugin_dir = dest / "usr" / "lib" / "LocalSR" / "gstreamer-1.0"
            plugin_dir.mkdir(parents=True)
            (plugin_dir / "libgstvpx.so").write_bytes(b"\x7fELFvpx")
            (plugin_dir / "libgsttauriasset.so").write_bytes(b"\x7fELFtauriasset")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if command[1:3] == ["--root-owner-group", "-b"]:
            src = Path(command[3])
            mixed_trees.append(
                sorted(p.relative_to(src).as_posix() for p in src.rglob("*") if p.is_file())
            )
            Path(command[4]).write_bytes(b"mixed-pruned-deb")
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(build.subprocess, "run", fake_run_mixed)
    build._prune_linux_deb_packages(tmp_path / "bundle")
    assert mixed_trees == [["usr/lib/LocalSR/gstreamer-1.0/libgstvpx.so"]]


def test_main_prunes_linux_deb_packages_when_building_deb(monkeypatch, tmp_path: Path) -> None:
    desktop = tmp_path / "desktop"
    (desktop / "node_modules").mkdir(parents=True)
    (desktop / "dist").mkdir(parents=True)
    engine = tmp_path / "engine"
    engine.mkdir(parents=True)
    cargo_target = tmp_path / "cargo-target"

    monkeypatch.setattr(build.sys, "platform", "linux")
    monkeypatch.setattr(build, "windows_host", lambda: False)
    monkeypatch.setattr(build, "DESKTOP", desktop)
    monkeypatch.setattr(build, "ENGINE_DIR", engine)
    monkeypatch.setattr(build, "write_bundle_overlay", lambda **kwargs: None)
    monkeypatch.setattr(build, "npm_executable", lambda: "npm")
    monkeypatch.setattr(
        build,
        "tauri_build_environment",
        lambda: {"CARGO_TARGET_DIR": str(cargo_target)},
    )
    monkeypatch.setattr(build, "run", lambda command, **kwargs: None)

    pruned_bundles: list[Path] = []
    monkeypatch.setattr(
        build,
        "_prune_linux_deb_packages",
        lambda bundles: pruned_bundles.append(bundles) or [],
    )
    monkeypatch.setattr(
        build.sys,
        "argv",
        ["build_tauri_preview.py", "--skip-worker", "--skip-checks", "--bundles", "deb"],
    )

    assert build.main() == 0
    assert pruned_bundles == [cargo_target / "release" / "bundle"]


def test_nsis_unified_elevation_and_admin_root_probe_compile() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")

    # .onInit, un.onInit, UpdateInstallModeShield, and PageLeaveInstallMode must all rely on
    # QueryTokenElevation ($InstallerElevated / $UninstallerElevated) without UserInfo::GetAccountType.
    for fn_name in (
        "Function UpdateInstallModeShield",
        "Function PageLeaveInstallMode",
        "Function .onInit",
        "Function un.onInit",
    ):
        start = template.index(fn_name)
        fn_body = template[start : template.index("FunctionEnd", start)]
        assert "UserInfo::GetAccountType" not in fn_body

    # Section Install must re-verify IsAdminControlledDir($INSTDIR) right after SetOutPath $INSTDIR.
    install_start = template.index("\nSection Install\n")
    install_body = template[install_start : template.index("\nSectionEnd\n", install_start)]
    after_set_out = install_body[
        install_body.index("SetOutPath $INSTDIR") : install_body.index("NSIS_HOOK_PREINSTALL")
    ]
    assert "Call IsAdminControlledDir" in after_set_out

    if shutil.which("makensis") or shutil.which("makensis.exe"):
        res = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts/verify_windows_nsis_admin_root.py"),
                "--compile-only",
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        assert "compiled cleanly" in res.stdout


def test_nsis_file_associations_never_hijack_alternate_media_types() -> None:
    template = (ROOT / "packaging/windows/installer.nsi").read_text(encoding="utf-8")
    config = json.loads((ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    associations = config["bundle"]["fileAssociations"]

    # Only LocalSR's own .localsr-run extension may claim default ownership;
    # every image and video extension group stays Alternate.
    default_exts = [
        ext
        for entry in associations
        if entry.get("rank", "Default") in ("Default", "Owner")
        for ext in entry["ext"]
    ]
    assert default_exts == ["localsr-run"]
    alternate_entries = [entry for entry in associations if entry.get("rank") == "Alternate"]
    assert {entry["name"] for entry in alternate_entries} == {
        "LocalSR image input",
        "LocalSR video input",
    }
    alternate_exts = [ext for entry in alternate_entries for ext in entry["ext"]]
    assert len(alternate_exts) == 43
    assert len(set(alternate_exts)) == 43

    # The NSIS template must not run Tauri's unconditional APP_ASSOCIATE / APP_UNASSOCIATE,
    # and Var InstallMode must be declared before LocalSRReadRegSz is compiled.
    assert "!insertmacro APP_ASSOCIATE " not in template
    assert "!insertmacro APP_UNASSOCIATE " not in template
    assert "!define /ifndef LOCALSR_SHCNF_FLUSHNOWAIT 0x3000" in template
    assert template.index("\nVar InstallMode\n") < template.index(
        "; BEGIN LOCALSR_FILE_ASSOCIATION_MACROS"
    )

    # Interactive upgrade must shield alternate media associations around legacy pre-0.8.4
    # uninstallers while mirroring any reassigned Default/Owner handler before ExecWait.
    reinstall_start = template.index("\nFunction PageLeaveReinstall\n")
    reinstall_body = template[reinstall_start : template.index("\nFunctionEnd\n", reinstall_start)]
    assert 'nsis_tauri_utils::SemverCompare "0.8.4-beta" $R7' in reinstall_body
    assert 'nsis_tauri_utils::SemverCompare $R7 "invalid"' in reinstall_body
    assert "SemverCompare $R7 $R7" not in reinstall_body
    for marker in (
        "LOCALSR_FILE_ASSOCIATION_MACROS",
        "LOCALSR_PRE_LEGACY_UNINSTALL_ASSOC",
        "LOCALSR_ROLLBACK_LEGACY_UNINSTALL_ASSOC",
        "LOCALSR_POST_LEGACY_UNINSTALL_ASSOC",
        "LOCALSR_INSTALL_FILE_ASSOC",
        "LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC",
        "LOCALSR_UNINSTALL_FILE_ASSOC",
    ):
        assert template.count(f"; BEGIN {marker}") == 1
        assert template.count(f"; END {marker}") == 1
    pre_pos = reinstall_body.index("; BEGIN LOCALSR_PRE_LEGACY_UNINSTALL_ASSOC")
    exec_pos = reinstall_body.index("ExecWait '$R1' $0", pre_pos)
    post_pos = reinstall_body.index("; BEGIN LOCALSR_POST_LEGACY_UNINSTALL_ASSOC", exec_pos)
    assert pre_pos < exec_pos < post_pos
    pre_block = reinstall_body[pre_pos:exec_pos]
    post_block = reinstall_body[post_pos:]
    assert "!insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_EXT" in pre_block
    assert "!insertmacro LOCALSR_PRE_LEGACY_UNINSTALL_DEFAULT" in pre_block
    assert '!if "{{association.rank}}" == "Alternate"' in pre_block
    assert '!error "Unhandled file association rank: {{association.rank}}"' in pre_block
    assert "${If} $AssocPreUninstError != " in pre_block
    rollback_pos = pre_block.index("; BEGIN LOCALSR_ROLLBACK_LEGACY_UNINSTALL_ASSOC")
    notify_pos = pre_block.index("!insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED", rollback_pos)
    bring_pos = pre_block.index("BringToFront", notify_pos)
    passive_pos = pre_block.index("${OrIf} $PassiveMode = 1", bring_pos)
    abort_pos = pre_block.index("Abort", passive_pos)
    assert rollback_pos < notify_pos < bring_pos < passive_pos < abort_pos
    assert "RegOpenKeyExW" in template
    assert "RegQueryValueExW" in template
    assert "0x0002" in template

    # System::Call inside file-association macros must use uppercase R0..R9 (never lowercase r2..r9).
    import re

    macros_block = template[
        template.index("; BEGIN LOCALSR_FILE_ASSOCIATION_MACROS") : template.index(
            "; END LOCALSR_FILE_ASSOCIATION_MACROS"
        )
    ]
    assert re.search(r"(?m)^[^;\n]*System::Call[^\n]*\b\.?r[0-9]\b", macros_block) is None
    assert "!insertmacro LOCALSR_POST_LEGACY_UNINSTALL_EXT" in post_block
    assert '!error "Unhandled file association rank: {{association.rank}}"' in post_block

    install_start = template.index("\nSection Install\n")
    install_body = template[install_start : template.index("\nSectionEnd\n", install_start)]
    assert "LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC" not in install_body
    assert "LOCALSR_UN_" not in install_body
    assert "Call un." not in install_body
    assert "; BEGIN LOCALSR_PREFLIGHT_INSTALL_FILE_ASSOC" in install_body
    assert install_body.index("; BEGIN LOCALSR_PREFLIGHT_INSTALL_FILE_ASSOC") < install_body.index(
        'File "${MAINBINARYSRCPATH}"'
    )
    assert "; BEGIN LOCALSR_REINSTALL_PREFLIGHT_FILE_ASSOC" in reinstall_body
    reinst_uninst_pos = reinstall_body.index("reinst_uninstall:")
    reinst_preflight_pos = reinstall_body.index(
        "; BEGIN LOCALSR_REINSTALL_PREFLIGHT_FILE_ASSOC", reinst_uninst_pos
    )
    assert reinst_preflight_pos < reinstall_body.index("HideWindow", reinst_uninst_pos)
    assert reinst_preflight_pos < reinstall_body.index("${If} $WixMode = 1", reinst_uninst_pos)
    assert reinst_preflight_pos < reinstall_body.index("; BEGIN LOCALSR_PRE_LEGACY_UNINSTALL_ASSOC")
    assert '!if "{{association.rank}}" == "Alternate"' in install_body
    assert '!else if "{{association.rank}}" == "Default"' in install_body
    assert '!else if "{{association.rank}}" == "Owner"' in install_body
    assert '!error "Unhandled file association rank: {{association.rank}}"' in install_body
    assert "!insertmacro LOCALSR_REGISTER_OPENWITH_APP" in install_body
    assert '!insertmacro LOCALSR_CLEAN_LEGACY_EXT "{{ext}}"' in install_body
    assert "!insertmacro LOCALSR_DELETE_LEGACY_CLASS" in install_body
    assert '!insertmacro LOCALSR_REGISTER_OPENWITH_EXT "{{ext}}"' in install_body
    assert '!insertmacro LOCALSR_ASSOCIATE_DEFAULT "{{ext}}"' in install_body
    assert "!insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED" in install_body
    assert "${If} $AssocRegisterError != " in install_body

    uninstall_start = template.index("\nSection Uninstall\n")
    uninstall_body = template[uninstall_start : template.index("\nSectionEnd\n", uninstall_start)]
    assert "; BEGIN LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC" in uninstall_body
    assert "!insertmacro LOCALSR_UN_PREFLIGHT_OWNED_OPENWITH" in uninstall_body
    assert '!insertmacro LOCALSR_UN_PREFLIGHT_OWNED_EXT "{{ext}}"' in uninstall_body
    assert uninstall_body.index(
        "; BEGIN LOCALSR_PREFLIGHT_UNINSTALL_FILE_ASSOC"
    ) < uninstall_body.index("Delete the app directory and its content from disk")
    assert "!insertmacro LOCALSR_UN_UNREGISTER_OPENWITH_APP" in uninstall_body
    assert '!insertmacro LOCALSR_UN_CLEAN_LEGACY_EXT "{{ext}}"' in uninstall_body
    assert "!insertmacro LOCALSR_UN_DELETE_LEGACY_CLASS" in uninstall_body
    assert "!insertmacro LOCALSR_NOTIFY_ASSOC_CHANGED" in uninstall_body

    # Probe helper must use LogicLib instead of fragile relative jumps across macros.
    probe_source = (ROOT / "scripts/verify_windows_nsis_file_associations.py").read_text(
        encoding="utf-8"
    )
    assert "IfErrors +2" not in probe_source
    assert "IfErrors 0 +2" not in probe_source
    assert "Goto +2" not in probe_source

    if shutil.which("makensis") or shutil.which("makensis.exe"):
        args = [
            sys.executable,
            str(ROOT / "scripts/verify_windows_nsis_file_associations.py"),
        ]
        if os.name != "nt":
            args.append("--compile-only")
        res = subprocess.run(args, capture_output=True, text=True, check=True)
        assert "compiled cleanly" in res.stdout or "verification passed" in res.stdout
