"""The pinned WebKitGTK for the Linux AppImages: pin, source bundle, dpkg gate and checks."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import build_source_bundle  # noqa: E402
import verify_shipped_binaries as gate  # noqa: E402

PIN = ROOT / "packaging/linux/webkitgtk.json"
SCRIPT = ROOT / "scripts/build_webkitgtk.sh"
WORKFLOW = ROOT / ".github/workflows/linux-appimages.yml"
ELF_MAGIC = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56
WEBKIT_FILES = (
    "usr/lib/libwebkit2gtk-4.1.so.0",
    "usr/lib/libjavascriptcoregtk-4.1.so.0",
    "usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/WebKitWebProcess",
    "usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/WebKitNetworkProcess",
    "usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/injected-bundle/libwebkit2gtkinjectedbundle.so",
)
NEEDS_TOOLCHAIN = pytest.mark.skipif(
    sys.platform != "linux" or not all(shutil.which(t) for t in ("cc", "readelf", "nm")),
    reason="needs Linux with cc, readelf and nm",
)


def _write(path: Path, data: bytes | str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def _arguments(inventory: Path, output: Path, **overrides) -> argparse.Namespace:
    values = dict(
        inventory=str(inventory),
        output=str(output),
        commit=None,
        media_source=None,
        opencv_source=None,
        apt_sources=False,
        allow_missing_host_sources=True,
        extra_source=None,
        environment=None,
    )
    values.update(overrides)
    return argparse.Namespace(**values)


def test_pin_names_an_upstream_release_by_sha256_with_the_ubuntu_layout() -> None:
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    version = pin["version"]
    assert version.count(".") == 2 and all(part.isdigit() for part in version.split("."))
    assert pin["url"] == f"https://webkitgtk.org/releases/webkitgtk-{version}.tar.xz"
    assert len(pin["sha256"]) == 64 and int(pin["sha256"], 16) >= 0
    for patch in pin["patches"]:
        assert (ROOT / patch).is_file(), patch
    args = pin["cmake_args"]
    # Tauri's bundler copies the helpers from /usr/lib/x86_64-linux-gnu/webkit2gtk-4.1.
    assert "-DCMAKE_INSTALL_PREFIX=/usr" in args
    assert "-DCMAKE_INSTALL_LIBDIR=lib/x86_64-linux-gnu" in args
    assert "-DCMAKE_INSTALL_LIBEXECDIR=lib/x86_64-linux-gnu" in args
    assert "-DUSE_GTK4=OFF" in args
    # The video compare views play media through GStreamer.
    assert not [a for a in args if a.startswith(("-DENABLE_VIDEO=", "-DUSE_GSTREAMER="))]
    assert pin["compiler"] == "gcc-12"


def _unified_diff_files(text: str) -> list[str]:
    """The files a unified diff changes; fails unless every hunk's line counts add up."""
    lines = text.splitlines()
    files: list[str] = []
    i = 0
    while i < len(lines):
        if not lines[i].startswith("--- a/"):
            assert not lines[i].startswith(("+++", "@@")), f"line {i + 1} outside a file diff"
            i += 1
            continue
        old = lines[i][len("--- a/") :].split("\t")[0]
        assert lines[i + 1].startswith("+++ b/"), f"line {i + 2}: no +++ b/ header"
        assert lines[i + 1][len("+++ b/") :].split("\t")[0] == old
        files.append(old)
        i += 2
        hunks = 0
        while i < len(lines) and lines[i].startswith("@@ "):
            ranges = lines[i].split("@@")[1].split()
            counts = [int((r[1:].split(",") + ["1"])[1]) for r in ranges]
            want_old, want_new = counts
            i += 1
            got_old = got_new = 0
            while i < len(lines) and (got_old < want_old or got_new < want_new):
                tag = lines[i][:1]
                assert tag in (" ", "-", "+", "\\"), f"line {i + 1}: {lines[i]!r} in a hunk"
                got_old += tag in (" ", "-")
                got_new += tag in (" ", "+")
                i += 1
            assert (got_old, got_new) == (want_old, want_new), f"hunk ending at line {i}"
            hunks += 1
        assert hunks, f"{old}: no hunk"
    return files


def test_every_pinned_patch_is_a_unified_diff_of_the_webkit_tree() -> None:
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    on_disk = sorted(p.relative_to(ROOT).as_posix() for p in PIN.parent.glob("webkitgtk-*.patch"))
    # The workflow's cache key hashes packaging/linux/webkitgtk-*.patch: every patch must match it,
    # and a patch file nobody applies would still churn the cache.
    assert sorted(pin["patches"]) == on_disk
    for patch in pin["patches"]:
        files = _unified_diff_files((ROOT / patch).read_text(encoding="utf-8"))
        assert files and all(f.startswith("Source/") for f in files), (patch, files)
        assert f"`{patch}`" in notices, f"THIRD_PARTY_NOTICES.md does not name {patch}"


def test_skia_colrv1_patch_is_pinned_and_guards_the_freetype_abi() -> None:
    patch = "packaging/linux/webkitgtk-skia-colrv1-freetype-abi.patch"
    assert patch in json.loads(PIN.read_text(encoding="utf-8"))["patches"]
    text = (ROOT / patch).read_text(encoding="utf-8")
    assert _unified_diff_files(text) == [
        "Source/ThirdParty/skia/src/ports/SkFontHost_FreeType_common.cpp"
    ]
    added = "\n".join(line[1:] for line in text.splitlines() if line.startswith("+"))
    # Only builds against pre-2.13 headers translate, and only when the runtime is 2.13+.
    assert "#if FREETYPE_MAJOR == 2 && FREETYPE_MINOR < 13" in added
    assert "FT_Library_Version(" in added
    # Every FT_Get_Paint goes through the shim, and a stop index past the line is refused.
    assert added.count("colrv1_get_paint(face, ") == 3
    assert "if (index >= colorStopCount) {" in added
    # It changes Skia code: Skia's licence, whose text the AppImage carries.
    assert "BSD-3-Clause" in text.split("\n--- a/")[0]
    assert "Source/ThirdParty/skia/LICENSE" in SCRIPT.read_text(encoding="utf-8")


@pytest.mark.skipif(sys.platform == "win32", reason="the build script runs on Linux")
def test_build_script_reads_the_pin_and_refuses_a_bad_one(tmp_path: Path) -> None:
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    version = subprocess.run(
        ["bash", str(SCRIPT), "version"], capture_output=True, text=True, check=True
    ).stdout.strip()
    assert version == pin["version"]
    bad = _write(tmp_path / "pin.json", json.dumps(pin | {"url": "https://example.org/w.tar.xz"}))
    refused = subprocess.run(
        ["bash", str(SCRIPT), "version"],
        capture_output=True,
        text=True,
        env={"PATH": "/usr/bin:/bin:/opt/homebrew/bin", "LOCALSR_WEBKITGTK_PIN": str(bad)},
        check=False,
    )
    assert refused.returncode != 0
    assert "webkitgtk.org" in refused.stderr


def test_appdir_with_webkitgtk_needs_the_pinned_source_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    appdir = tmp_path / "squashfs-root"
    for name in WEBKIT_FILES:
        _write(appdir / name, ELF_MAGIC)
    with pytest.raises(SystemExit, match="--extra-source webkitgtk"):
        build_source_bundle.build(_arguments(appdir, tmp_path / "out-missing"))

    tarball_bytes = b"pretend upstream tarball"
    pin = {
        "version": "9.8.7",
        "sha256": hashlib.sha256(tarball_bytes).hexdigest(),
        "patches": ["packaging/linux/fix.patch"],
    }
    monkeypatch.setattr(
        build_source_bundle, "WEBKITGTK_PIN", _write(tmp_path / "pin.json", json.dumps(pin))
    )
    source = tmp_path / "source"
    _write(source / "webkitgtk-9.8.7.tar.xz", b"another tarball")
    for name in ("fix.patch", "build_webkitgtk.sh", "webkitgtk.json", "BUILD-INFO.txt"):
        _write(source / name, name)
    _write(source / "licences/Source_WebCore_LICENSE-LGPL-2.1", "LGPL-2.1")
    with pytest.raises(SystemExit, match="pinned SHA-256"):
        build_source_bundle.build(
            _arguments(appdir, tmp_path / "out-wrong", extra_source=[f"webkitgtk={source}"])
        )
    _write(source / "webkitgtk-9.8.7.tar.xz", tarball_bytes)
    (source / "BUILD-INFO.txt").unlink()
    with pytest.raises(SystemExit, match="BUILD-INFO.txt"):
        build_source_bundle.build(
            _arguments(appdir, tmp_path / "out-partial", extra_source=[f"webkitgtk={source}"])
        )
    _write(source / "BUILD-INFO.txt", "configure line")
    with pytest.raises(SystemExit, match="not a single file"):
        build_source_bundle.build(
            _arguments(
                appdir,
                tmp_path / "out-file",
                extra_source=[f"webkitgtk={source / 'webkitgtk-9.8.7.tar.xz'}"],
            )
        )
    output = tmp_path / "out-ok"
    report = build_source_bundle.build(
        _arguments(appdir, output, extra_source=[f"webkitgtk={source}"])
    )
    assert "webkitgtk" in report["components"]
    assert (output / "extra-sources/webkitgtk/webkitgtk-9.8.7.tar.xz").read_bytes() == tarball_bytes
    assert "extra-sources/webkitgtk/" in (output / "README.md").read_text(encoding="utf-8")

    # A .deb tree has no WebKitGTK of its own and needs no such source.
    deb = tmp_path / "deb"
    _write(deb / "usr/bin/localsr-next", ELF_MAGIC)
    assert (
        "webkitgtk"
        not in build_source_bundle.build(_arguments(deb, tmp_path / "out-deb"))["components"]
    )


def test_gate_matches_the_pinned_build_only_when_no_dpkg_package_claims_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in WEBKIT_FILES:
        _write(tmp_path / name, ELF_MAGIC)
    _write(
        tmp_path / "engine/_internal/THIRD_PARTY_NOTICES.md",
        (ROOT / "THIRD_PARTY_NOTICES.md").read_bytes(),
    )
    manifest = gate.load_manifest(gate.DEFAULT_MANIFEST)

    monkeypatch.setattr(gate, "dpkg_owner", lambda _path: None)
    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        check_notices=True,
        source_report={"components": {"webkitgtk": {}}},
        repo_root=tmp_path,
    )
    assert report["passed"], report
    # Without the pinned source in the bundle, the gate refuses.
    report = gate.verify_trees(
        [tmp_path],
        platform_name="linux",
        manifest=manifest,
        verify_dpkg=True,
        source_report={"components": {"ubuntu-source-packages": []}},
        repo_root=tmp_path,
    )
    assert not report["passed"]
    # If Ubuntu's package still owned the files (install skipped the dpkg removal), the generic
    # host rule matches too and the gate fails closed instead of shipping Ubuntu's source.
    monkeypatch.setattr(gate, "dpkg_owner", lambda _path: "libwebkit2gtk-4.1-0")
    report = gate.verify_trees(
        [tmp_path], platform_name="linux", manifest=manifest, verify_dpkg=True, repo_root=tmp_path
    )
    assert not report["passed"]
    assert {item["file"] for item in report["ambiguous"]} == set(WEBKIT_FILES)


def test_workflow_installs_the_pinned_build_before_bundling_and_restores_it_for_the_deb() -> None:
    text = WORKFLOW.read_text(encoding="utf-8")
    jobs = text.split("\n  appimage:\n", 1)[1]
    tier_a, labs = jobs.split("\n  appimage-labs:\n", 1)
    for job in (tier_a, labs):
        install = job.index("scripts/build_webkitgtk.sh install /mnt/lsr/webkitgtk")
        build = job.index("python scripts/build_tauri_preview.py --skip-checks --bundles appimage")
        assert install < build
        assert "scripts/build_webkitgtk.sh check-appdir /mnt/lsr/extract/squashfs-root" in job
        assert "--extra-source webkitgtk=/mnt/lsr/webkitgtk/source" in job
    restore = tier_a.index("scripts/build_webkitgtk.sh restore /mnt/lsr/webkitgtk")
    deb = tier_a.index("--bundles deb")
    assert restore < deb
    assert "scripts/build_webkitgtk.sh check-symbols" in tier_a
    # The tier-A job also waits for the source-built NVSHMEM (scripts/build_nvshmem.py).
    assert "needs: [webkitgtk, nvshmem]" in tier_a
    # The Labs job also waits for the CUDA 12 NVSHMEM build, but runs its other legs when that
    # build fails (only the CUDA 12 (Legacy) leg uses it).
    assert "needs: [plan-labs, webkitgtk, nvshmem-cu12]" in labs
    assert "!cancelled()" in labs and "needs.webkitgtk.result == 'success'" in labs
    # No apt-get install between removing Ubuntu's packages and putting them back.
    between = tier_a[tier_a.index("scripts/build_webkitgtk.sh install") : restore]
    assert "apt-get install" not in between


def _cc(source: Path, output: Path, *flags: str) -> None:
    subprocess.run(["cc", *flags, "-o", str(output), str(source)], check=True)


@NEEDS_TOOLCHAIN
def test_check_symbols_refuses_a_host_importing_a_function_the_system_lacks(tmp_path: Path) -> None:
    old = _write(tmp_path / "old.c", "void webkit_old(void) {}\n")
    new = _write(tmp_path / "new.c", "void webkit_old(void) {}\nvoid webkit_new(void) {}\n")
    (tmp_path / "old").mkdir()
    (tmp_path / "new").mkdir()
    _cc(
        old,
        tmp_path / "old/libwebkit2gtk-4.1.so.0",
        "-shared",
        "-fPIC",
        "-Wl,-soname,libwebkit2gtk-4.1.so.0",
    )
    _cc(
        new,
        tmp_path / "new/libwebkit2gtk-4.1.so.0",
        "-shared",
        "-fPIC",
        "-Wl,-soname,libwebkit2gtk-4.1.so.0",
    )
    main = _write(
        tmp_path / "main.c",
        "void webkit_old(void);\nvoid webkit_new(void);\nint main(void){webkit_old();webkit_new();return 0;}\n",
    )
    subprocess.run(
        [
            "cc",
            "-o",
            str(tmp_path / "host"),
            str(main),
            f"-L{tmp_path / 'new'}",
            "-l:libwebkit2gtk-4.1.so.0",
        ],
        check=True,
    )
    ok = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "check-symbols",
            str(tmp_path / "host"),
            str(tmp_path / "new/libwebkit2gtk-4.1.so.0"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    refused = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "check-symbols",
            str(tmp_path / "host"),
            str(tmp_path / "old/libwebkit2gtk-4.1.so.0"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "webkit_new" in refused.stderr


@NEEDS_TOOLCHAIN
def test_check_appdir_compares_build_ids_with_the_pinned_tar(tmp_path: Path) -> None:
    pinned_src = _write(tmp_path / "a.c", "int webkit_a(void) { return 1; }\n")
    other_src = _write(tmp_path / "b.c", "int webkit_a(void) { return 2; }\n")
    stage = tmp_path / "stage"
    lib = stage / "usr/lib/x86_64-linux-gnu"
    helpers = lib / "webkit2gtk-4.1"
    helpers.mkdir(parents=True)
    names = ["libwebkit2gtk-4.1.so.0", "libjavascriptcoregtk-4.1.so.0"]
    for name in names:
        _cc(pinned_src, lib / name, "-shared", "-fPIC", "-Wl,--build-id")
    main = _write(tmp_path / "main.c", "int main(void) { return 0; }\n")
    for name in ("WebKitWebProcess", "WebKitNetworkProcess"):
        _cc(main, helpers / name, "-Wl,--build-id")
    out = tmp_path / "out"
    out.mkdir()
    with tarfile.open(out / "webkitgtk-jammy.tar", "w") as archive:
        archive.add(stage / "usr", arcname="usr")
    appdir = tmp_path / "squashfs-root"
    (appdir / "usr/lib").mkdir(parents=True)
    for name in names:
        shutil.copy2(lib / name, appdir / "usr/lib" / name)
    shutil.copytree(helpers, appdir / "usr/lib/x86_64-linux-gnu/webkit2gtk-4.1")
    script = SCRIPT.read_text(encoding="utf-8")
    notice_files = script.split("\nnotice_files=(", 1)[1].split(")\n", 1)[0].split()
    for name in [*notice_files, "WebKitGTK-file-notices.txt"]:
        _write(appdir / "usr/share/doc/webkitgtk-localsr" / name.replace("/", "_"), "licence\n")
    ok = subprocess.run(
        ["bash", str(SCRIPT), "check-appdir", str(appdir), str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0, ok.stderr
    # An AppImage without one of the build's licence files is refused.
    angle = appdir / "usr/share/doc/webkitgtk-localsr/Source_ThirdParty_ANGLE_LICENSE"
    angle.unlink()
    missing = subprocess.run(
        ["bash", str(SCRIPT), "check-appdir", str(appdir), str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert missing.returncode != 0
    assert (
        "lacks the licence file usr/share/doc/webkitgtk-localsr/Source_ThirdParty_ANGLE_LICENSE"
        in missing.stderr
    )
    _write(angle, "licence\n")
    # So is one without the collected per-file notices.
    collected = appdir / "usr/share/doc/webkitgtk-localsr/WebKitGTK-file-notices.txt"
    collected.unlink()
    no_file_notices = subprocess.run(
        ["bash", str(SCRIPT), "check-appdir", str(appdir), str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert no_file_notices.returncode != 0
    assert "WebKitGTK-file-notices.txt" in no_file_notices.stderr
    _write(collected, "notices\n")
    # A different build of the same file (Ubuntu's, say) is refused.
    _cc(other_src, appdir / "usr/lib/libwebkit2gtk-4.1.so.0", "-shared", "-fPIC", "-Wl,--build-id")
    refused = subprocess.run(
        ["bash", str(SCRIPT), "check-appdir", str(appdir), str(out)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode != 0
    assert "not the pinned build's" in refused.stderr
