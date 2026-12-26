"""Licence notices of what the Linux AppImages and the model downloads carry (0.8.0 review C)."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import build_source_bundle  # noqa: E402
import build_tauri_preview  # noqa: E402
import verify_shipped_binaries as gate  # noqa: E402

NOTICES = ROOT / "THIRD_PARTY_NOTICES.md"
MODEL_LICENSES = ROOT / "docs/model-licenses.md"
WEBKITGTK_SCRIPT = ROOT / "scripts/build_webkitgtk.sh"
MANIFEST = ROOT / "packaging/third-party/binaries.json"


def _write(path: Path, data: bytes | str = b"x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


# Which Ubuntu package owns each library basename on the fake build host.
OWNERS = {
    "libgtk-3.so.0": "libgtk-3-0",
    "libjpeg.so.8": "libjpeg-turbo8",
    "libxcb.so.1": "libxcb1",
    "libdb-5.3.so": "libdb5.3",
    "libquadmath.so.0": "libquadmath0",
}


def _fake_dpkg(command, **kwargs):
    assert command[:2] == ["dpkg", "-S"], command
    lines = []
    for pattern in command[2:]:
        name = pattern.removeprefix("*/")
        if name in OWNERS:
            lines.append(f"{OWNERS[name]}:amd64: /usr/lib/x86_64-linux-gnu/{name}")
    return argparse.Namespace(stdout="\n".join(lines) + "\n", returncode=0 if lines else 1)


def _host(tmp_path: Path) -> tuple[Path, Path, Path]:
    appdir = tmp_path / "LocalSR.AppDir"
    _write(appdir / "AppRun", b"#!/bin/sh\n")
    for name in ("libgtk-3.so.0", "libjpeg.so.8", "libxcb.so.1", "libdb-5.3.so"):
        _write(appdir / "usr/lib" / name, b"\x7fELF")
    _write(appdir / "usr/lib/LocalSR/engine/_internal/libquadmath.so.0", b"\x7fELF")
    _write(appdir / "usr/lib/LocalSR/engine/_internal/libtorch_cpu.so", b"\x7fELF")
    doc = tmp_path / "doc"
    licences = tmp_path / "common-licenses"
    _write(
        doc / "libgtk-3-0/copyright", "GTK\nLicense: LGPL-2+\n /usr/share/common-licenses/LGPL-2.\n"
    )
    _write(doc / "libjpeg-turbo8/copyright", "libjpeg-turbo\nLicense: BSD-3-clause\n")
    _write(doc / "libxcb1/copyright", "libxcb\nLicense: X11\n")
    _write(doc / "libdb5.3/copyright", "Berkeley DB\nLicense: Sleepycat\n")
    # libquadmath0's doc directory is a symlink into gcc-12-base, as on Ubuntu.
    _write(doc / "gcc-12-base/copyright", "GCC\nsee /usr/share/common-licenses/GFDL-1.3\n")
    (doc / "libquadmath0").symlink_to("gcc-12-base", target_is_directory=True)
    for name in (*build_source_bundle.REQUIRED_COMMON_LICENCES, "GFDL-1.3", "MPL-2.0"):
        _write(licences / name, f"{name} text\n")
    return appdir, doc, licences


def test_every_package_whose_source_ships_gets_its_copyright_file(tmp_path, monkeypatch):
    appdir, doc, licences = _host(tmp_path)
    monkeypatch.setattr(build_source_bundle.subprocess, "run", _fake_dpkg)
    libraries = build_source_bundle.host_libraries(build_source_bundle.inventory(appdir))
    shipped = build_source_bundle.host_library_packages(libraries)
    assert shipped == set(OWNERS.values())

    staged = build_source_bundle.stage_host_package_notices(
        appdir, doc_root=doc, licence_root=licences
    )

    assert staged == sorted(shipped)
    for package in shipped:
        copied = appdir / "usr/share/doc" / package / "copyright"
        assert copied.is_file() and not copied.is_symlink()
    # The symlinked doc directory's real file is copied, not the link.
    assert (appdir / "usr/share/doc/libquadmath0/copyright").read_text().startswith("GCC")
    common = {path.name for path in (appdir / "usr/share/common-licenses").iterdir()}
    # The required texts, plus those a copyright file cites; not every text the host has.
    assert common == {*build_source_bundle.REQUIRED_COMMON_LICENCES, "GFDL-1.3"}
    assert build_source_bundle.missing_host_package_notices(appdir, libraries) == []


def test_apt_sources_and_notices_use_the_same_package_list(tmp_path, monkeypatch):
    seen = []

    def packages(libraries):
        seen.append(list(libraries))
        return {"libdemo1"}

    def fake_run(command, **kwargs):
        if command[:2] == ["dpkg", "-s"]:
            return argparse.Namespace(stdout="Package: libdemo1\nVersion: 1.0\n", returncode=0)
        if command[:3] == ["apt-get", "source", "--download-only"]:
            cwd = Path(kwargs["cwd"])
            (cwd / "libdemo1_1.0.tar.xz").write_bytes(b"demo")
            digest = build_source_bundle.sha256(cwd / "libdemo1_1.0.tar.xz")
            (cwd / "libdemo1_1.0.dsc").write_text(
                f"Checksums-Sha256:\n {digest} 4 libdemo1_1.0.tar.xz\n"
            )
            return argparse.Namespace(stdout="", returncode=0)
        raise AssertionError(command)

    monkeypatch.setattr(build_source_bundle, "host_library_packages", packages)
    monkeypatch.setattr(build_source_bundle.subprocess, "run", fake_run)
    specs = build_source_bundle.apt_sources(["usr/lib/libdemo.so.1"], tmp_path, tmp_path / "out")
    assert specs == ["libdemo1=1.0"]
    assert seen == [["usr/lib/libdemo.so.1"]]


def test_staging_refuses_a_package_without_a_copyright_file(tmp_path, monkeypatch):
    appdir, doc, licences = _host(tmp_path)
    (doc / "libdb5.3/copyright").unlink()
    monkeypatch.setattr(build_source_bundle.subprocess, "run", _fake_dpkg)
    with pytest.raises(SystemExit, match="libdb5.3"):
        build_source_bundle.stage_host_package_notices(appdir, doc_root=doc, licence_root=licences)


def test_staging_refuses_a_host_without_the_required_licence_texts(tmp_path, monkeypatch):
    appdir, doc, licences = _host(tmp_path)
    (licences / "GPL-3").unlink()
    monkeypatch.setattr(build_source_bundle.subprocess, "run", _fake_dpkg)
    with pytest.raises(SystemExit, match="GPL-3"):
        build_source_bundle.stage_host_package_notices(appdir, doc_root=doc, licence_root=licences)


def test_source_bundle_names_the_notices_an_appimage_lacks(tmp_path, monkeypatch):
    appdir, doc, licences = _host(tmp_path)
    monkeypatch.setattr(build_source_bundle.subprocess, "run", _fake_dpkg)
    libraries = build_source_bundle.host_libraries(build_source_bundle.inventory(appdir))
    missing = build_source_bundle.missing_host_package_notices(appdir, libraries)
    assert "usr/share/doc/libdb5.3/copyright" in missing
    assert "usr/share/doc/libquadmath0/copyright" in missing
    assert "usr/share/common-licenses/GPL-2" in missing
    # main() runs this check for AppImage inventories (an AppRun at the top) with --apt-sources.
    source = (ROOT / "scripts/build_source_bundle.py").read_text(encoding="utf-8")
    block = source.split("if arguments.apt_sources:", 1)[1].split("elif not arguments", 1)[0]
    assert '(tree / "AppRun").exists()' in block
    assert "missing_host_package_notices(tree, host)" in block


def test_repack_stages_package_and_webkitgtk_notices(tmp_path, monkeypatch):
    appdir = tmp_path / "LocalSR.AppDir"
    appdir.mkdir()
    webkit = _write(tmp_path / "webkitgtk-localsr/Source_ThirdParty_ANGLE_LICENSE", "ANGLE")
    calls = []
    monkeypatch.setattr(build_tauri_preview, "WEBKITGTK_NOTICE_DIR", webkit.parent)
    monkeypatch.setattr(build_tauri_preview.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(
        build_source_bundle,
        "stage_host_package_notices",
        lambda tree: calls.append(tree) or ["libgtk-3-0"],
    )
    assert build_tauri_preview.stage_host_package_notices(appdir) == ["libgtk-3-0"]
    assert calls == [appdir]
    copied = appdir / "usr/share/doc/webkitgtk-localsr/Source_ThirdParty_ANGLE_LICENSE"
    assert copied.read_text() == "ANGLE"
    # The repack stages the notices after the last pruning step and before mksquashfs.
    source = (ROOT / "scripts/build_tauri_preview.py").read_text(encoding="utf-8")
    repack = source.split("def _repack_linux_appimages_with_system_mksquashfs(", 1)[1]
    repack = repack.split("\ndef ", 1)[0]
    assert (
        repack.index("prune_unused_pixbuf_loaders(appdir)")
        < repack.index("remove_engine_library_copies(appdir)")
        < repack.index("verify_no_forbidden_appdir_libraries(appdir)")
        < repack.index("stage_host_package_notices(appdir)")
        < repack.index("mksquashfs,")
    )


def _elf_tree(appdir: Path, elves: dict[str, tuple[str | None, set[str]]], monkeypatch) -> None:
    for relative in elves:
        _write(appdir / relative, b"\x7fELF" + bytes(12))

    def dynamic(path: Path) -> tuple[str | None, set[str]]:
        return elves[path.relative_to(appdir).as_posix()]

    monkeypatch.setattr(build_tauri_preview, "_elf_dynamic", dynamic)


LOADERS_CACHE = """# GdkPixbuf Image Loader Modules file
# Automatically generated file, do not edit
#
"libpixbufloader-png.so"
"png" 5 "gdk-pixbuf" "PNG" "LGPL"
"image/png" ""
"png" ""
"\\211PNG\\r\\n\\032\\n" "" 100

"libpixbufloader-tiff.so"
"tiff" 6 "gdk-pixbuf" "TIFF" "LGPL"
"image/tiff" ""
"tiff" "tif" ""
"MM \\x2a" "  z " 100

"libpixbufloader-svg.so"
"svg" 6 "gdk-pixbuf" "Scalable Vector Graphics" "LGPL"
"image/svg+xml" ""
"svg" ""
" <svg" "*    " 100

"""


def test_tiff_pixbuf_loader_goes_with_libtiff_and_libjbig(tmp_path, monkeypatch):
    appdir = tmp_path / "LocalSR.AppDir"
    loader_dir = "usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders"
    elves = {
        "usr/bin/localsr": (None, {"libwebkit2gtk-4.1.so.0"}),
        "usr/lib/libwebkit2gtk-4.1.so.0": ("libwebkit2gtk-4.1.so.0", {"libjpeg.so.8"}),
        "usr/lib/libpixbufloader-tiff.so": (None, {"libtiff.so.5"}),
        f"{loader_dir}/libpixbufloader-tiff.so": (None, {"libtiff.so.5"}),
        "usr/lib/libpixbufloader-svg.so": (None, {"librsvg-2.so.2"}),
        "usr/lib/librsvg-2.so.2": ("librsvg-2.so.2", {"libjpeg.so.8"}),
        "usr/lib/libtiff.so.5": (
            "libtiff.so.5",
            {"libjbig.so.0", "libjpeg.so.8", "libdeflate.so.0"},
        ),
        "usr/lib/libjbig.so.0": ("libjbig.so.0", set()),
        "usr/lib/libdeflate.so.0": ("libdeflate.so.0", set()),
        "usr/lib/libjpeg.so.8": ("libjpeg.so.8", set()),
    }
    _elf_tree(appdir, elves, monkeypatch)
    cache = _write(
        appdir / "usr/lib/x86_64-linux-gnu/gdk-pixbuf-2.0/2.10.0/loaders.cache", LOADERS_CACHE
    )

    removed = build_tauri_preview.prune_unused_pixbuf_loaders(appdir)

    assert sorted(path.relative_to(appdir).as_posix() for path in removed) == sorted(
        [
            "usr/lib/libpixbufloader-tiff.so",
            f"{loader_dir}/libpixbufloader-tiff.so",
            "usr/lib/libtiff.so.5",
            "usr/lib/libjbig.so.0",
            "usr/lib/libdeflate.so.0",
        ]
    )
    for kept in (
        "usr/lib/libjpeg.so.8",
        "usr/lib/libpixbufloader-svg.so",
        "usr/lib/librsvg-2.so.2",
    ):
        assert (appdir / kept).is_file()
    text = cache.read_text()
    assert "libpixbufloader-tiff.so" not in text and '"image/tiff"' not in text
    assert '"libpixbufloader-png.so"' in text and '"libpixbufloader-svg.so"' in text
    build_tauri_preview.verify_no_forbidden_appdir_libraries(appdir)


def test_libjbig_still_needed_elsewhere_fails_the_build(tmp_path, monkeypatch):
    appdir = tmp_path / "LocalSR.AppDir"
    elves = {
        "usr/bin/localsr": (None, {"libwebkit2gtk-4.1.so.0"}),
        # Something besides the TIFF loader links libtiff: it stays, and so does libjbig.
        "usr/lib/libwebkit2gtk-4.1.so.0": ("libwebkit2gtk-4.1.so.0", {"libtiff.so.5"}),
        "usr/lib/libpixbufloader-tiff.so": (None, {"libtiff.so.5"}),
        "usr/lib/libtiff.so.5": ("libtiff.so.5", {"libjbig.so.0"}),
        "usr/lib/libjbig.so.0": ("libjbig.so.0", set()),
    }
    _elf_tree(appdir, elves, monkeypatch)
    build_tauri_preview.prune_unused_pixbuf_loaders(appdir)
    assert (appdir / "usr/lib/libjbig.so.0").is_file()
    with pytest.raises(SystemExit, match="usr/lib/libjbig.so.0"):
        build_tauri_preview.verify_no_forbidden_appdir_libraries(appdir)


@pytest.mark.parametrize("package", ["libjbig0", "libslang2", "libcaca0", "libgpm2"])
def test_gpl_only_host_packages_never_pass_the_dpkg_gate(package):
    assert gate.FORBIDDEN_DPKG_PACKAGES.search(package)


def test_dpkg_gate_refuses_libjbig_and_the_tiff_loader(tmp_path, monkeypatch):
    owners = {
        "usr/lib/libjbig.so.0": "libjbig0",
        "usr/lib/libpixbufloader-tiff.so": "libgdk-pixbuf-2.0-0",
        "usr/lib/libgtk-3.so.0": "libgtk-3-0",
    }

    def owner(canonical):
        package = owners.get(canonical)
        return None if package is None or gate.FORBIDDEN_DPKG_PACKAGES.search(package) else package

    for relative in owners:
        _write(tmp_path / relative, b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56)
    monkeypatch.setattr(gate, "dpkg_owner", owner)
    report = gate.verify_trees(
        [tmp_path], platform_name="linux", manifest=gate.load_manifest(MANIFEST), verify_dpkg=True
    )
    assert sorted(report["unmatched"]) == [
        "usr/lib/libjbig.so.0",
        "usr/lib/libpixbufloader-tiff.so",
    ]
    assert not report["passed"]


def test_host_library_entry_points_at_the_staged_copyright_files():
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    entry = next(e for e in manifest["entries"] if e["id"] == "linux-ubuntu-host-libraries")
    assert entry["notice"] == "usr/share/doc/*/copyright"
    assert entry["licence"] != "LGPL-2.1-or-later"
    assert "Sleepycat" in entry["basis"]


def _notice_files() -> list[str]:
    script = WEBKITGTK_SCRIPT.read_text(encoding="utf-8")
    block = script.split("\nnotice_files=(", 1)[1].split(")\n", 1)[0]
    return block.split()


def test_webkitgtk_ships_the_licences_of_the_code_it_compiles_in():
    files = _notice_files()
    for required in (
        "Source/ThirdParty/ANGLE/LICENSE",
        "Source/ThirdParty/ANGLE/src/common/third_party/xxhash/LICENSE",
        "Source/ThirdParty/skia/LICENSE",
        "Source/ThirdParty/skia/modules/skcms/LICENSE",
        "Source/ThirdParty/pdfjs/LICENSE",
        "Source/ThirdParty/pdfjs/web/standard_fonts/LICENSE_LIBERATION",
        "Source/ThirdParty/libsysprof-capture/COPYING",
        "Source/WebCore/LICENSE-APPLE",
        "Source/WTF/wtf/dtoa/LICENSE",
        "Source/WTF/wtf/fast_float/LICENSE",
        "Source/WTF/LICENSE-dragonbox.txt",
        "Source/WTF/wtf/simdutf/LICENSE-simdutf.txt",
        "Source/WTF/LICENSE-simde.txt",
        "Source/WTF/LICENSE-libc++.txt",
        "Source/WTF/LICENSE-LLVM.txt",
        "Source/WTF/icu/LICENSE",
        "Source/JavaScriptCore/disassembler/zydis/LICENSE-zydis.txt",
        "Source/JavaScriptCore/disassembler/zydis/LICENSE-zycore.txt",
        "Source/JavaScriptCore/runtime/temporal/core/LICENSE-temporal_rs.txt",
        "Source/JavaScriptCore/runtime/temporal/core/LICENSE-icu4x.txt",
        "Source/WebInspectorUI/UserInterface/External/CodeMirror/LICENSE",
        "Source/WebInspectorUI/UserInterface/External/CSSDocumentation/LICENSE",
        "Source/WebInspectorUI/UserInterface/External/Esprima/LICENSE",
        "Source/WebInspectorUI/UserInterface/External/three.js/LICENSE",
    ):
        assert required in files
    script = WEBKITGTK_SCRIPT.read_text(encoding="utf-8")
    assert "notice_dir=/usr/share/doc/webkitgtk-localsr" in script
    assert Path("/usr/share/doc/webkitgtk-localsr") == build_tauri_preview.WEBKITGTK_NOTICE_DIR
    install = script.split("\n  install)\n", 1)[1].split("\n    ;;\n", 1)[0]
    assert '"${notice_files[@]/#/webkitgtk-$version/}"' in install
    assert 'sudo cp "$notices/$f" "$notice_dir/' in install
    # The per-file notices come from the pinned tarball too, so a cached build needs no rebuild.
    assert 'webkitgtk_file_notices.py" "$out/source/webkitgtk-$version.tar.xz"' in install
    assert 'sudo cp "$notices/$file_notices" "$notice_dir/$file_notices"' in install
    assert "file_notices=WebKitGTK-file-notices.txt" in script
    restore = script.split("\n  restore)\n", 1)[1].split("\n    ;;\n", 1)[0]
    assert 'sudo rm -rf "$notice_dir"' in restore
    check = script.split("\n  check-appdir)\n", 1)[1].split("\n    ;;\n", 1)[0]
    assert 'for f in "${notice_files[@]}" "$file_notices"; do' in check
    assert "lacks the licence file" in check
    # The pin, whose hash keys the two-hour CI build cache, is unchanged by the notice list.
    assert "notice" not in (ROOT / "packaging/linux/webkitgtk.json").read_text(encoding="utf-8")


def test_webkitgtk_notice_names_every_compiled_in_component():
    text = NOTICES.read_text(encoding="utf-8")
    section = text.split("## Linux AppImage WebKitGTK notice", 1)[1].split("\n## ", 1)[0]
    for name in ("ANGLE", "xxHash", "Skia", "skcms", "pdf.js", "Liberation", "libsysprof-capture"):
        assert name in section
    assert "usr/share/doc/webkitgtk-localsr/" in section
    assert "Copyright 2015 The Chromium Authors" in section
    assert "keeps its own notices,\nwhich are in the source tarball" not in section
    flat = re.sub(r"\s+", " ", section)
    for name in (
        "double-conversion",
        "fast_float",
        "dragonbox",
        "simdutf",
        "SIMDe",
        "libc++",
        "LLVM-exception",
        "Zydis",
        "temporal_rs",
        "ICU4X",
        "CodeMirror",
        "Esprima",
        "three.js",
        "Mozilla Public License 2.0",
        "directory.js",
        "WebKitGTK-file-notices.txt",
    ):
        assert name in flat, name


def test_webkitgtk_notice_says_how_to_use_a_modified_webkitgtk():
    """LGPL-2.1 section 6: the user must be able to swap in a modified library."""
    text = NOTICES.read_text(encoding="utf-8")
    section = re.sub(
        r"\s+", " ", text.split("## Linux AppImage WebKitGTK notice", 1)[1].split("\n## ", 1)[0]
    )
    for step in (
        "--appimage-extract",
        "scripts/build_webkitgtk.sh build OUT",
        "squashfs-root/usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/",
        "s|/usr|././|g",
        "squashfs-root/AppRun",
    ):
        assert step in section, step
    readme = (ROOT / "scripts/build_source_bundle.py").read_text(encoding="utf-8")
    assert "To use a modified WebKitGTK, rebuild it with that script" in readme


def test_vcpp_runtime_notice_passes_on_microsofts_end_user_terms():
    text = NOTICES.read_text(encoding="utf-8")
    section = text.split("## Microsoft Visual C++ runtime redistribution notice", 1)[1]
    assert (
        "require distributors and external end users to agree to terms that protect the "
        "Distributable Code at least as much as this agreement." in section
    )
    flat = re.sub(r"\s+", " ", section)
    for term in (
        "licensed, not sold",
        "only as part of LocalSR",
        "reverse engineer, decompile or disassemble",
        "except where applicable law permits",
        "Microsoft's names or trademarks",
        "stand-alone offering",
        'provided "as is"',
        "provides no support",
        "Anyone who redistributes LocalSR must pass these terms on",
    ):
        assert term in flat, term


def test_faces_weights_are_polyform_shield_everywhere():
    text = re.sub(r"\s+", " ", NOTICES.read_text(encoding="utf-8"))
    faces = text.split("**LocalSR Faces**", 1)[1].split("- **", 1)[0]
    assert "PolyForm Shield License 1.0.0" in faces
    assert "recorded under Apache-2.0" not in faces
    table = (ROOT / "docs/models/README.md").read_text(encoding="utf-8")
    row = next(line for line in table.splitlines() if line.startswith("| LocalSR Faces |"))
    assert row.rstrip().endswith("| PolyForm Shield 1.0.0 |")


def test_fal_outpaint_lora_is_in_both_licence_documents():
    catalog = json.loads((ROOT / "src/localsr/core/edit_catalog.json").read_text(encoding="utf-8"))
    model = next(m for m in catalog["models"] if m["model_id"] == "flux2_klein_4b_expand")
    (file,) = model["files"]
    revision = file["download_url"].split("/resolve/", 1)[1].split("/", 1)[0]
    for document in (NOTICES, MODEL_LICENSES):
        text = re.sub(r"\s+", " ", document.read_text(encoding="utf-8"))
        assert "flux2_klein_4b_expand" in text
        assert model["source_url"] in text
        assert revision in text
        assert file["filename"] in text
        assert file["sha256"] in text
        assert f"{file['size_bytes']:,}" in text
        entry = text.split("flux2_klein_4b_expand", 1)[1][:900]
        assert "Apache-2.0" in entry and "not included in installers" in entry


def test_prune_appdir_dev_artifacts_removes_static_archives_and_dev_linker_links(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI runs 51668413575 and 51749092149 bundled io-wmf.a (libwmf-dev) and 7 unversioned
    -dev .so linker files under usr/lib/. Pruning must drop static/libtool archives and
    redundant -dev linker .so files while keeping every runtime plugin, unversioned-SONAME
    host library (libdb-5.3.so), dangling link (for the gate to catch), and engine binary."""
    appdir = tmp_path / "LocalSR.AppDir"
    elf = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56
    archive = b"!<arch>\n" + b"\x00" * 60

    # Static and libtool archives under usr/lib (outside engine).
    wmf_a = _write(appdir / "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/io-wmf.a", archive)
    wmf_la = _write(
        appdir / "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/io-wmf.la", "# libtool library\n"
    )
    top_a = _write(appdir / "usr/lib/lib stray.a".replace(" ", ""), archive)

    # Runtime libraries and their unversioned -dev linker symlinks in usr/lib.
    runtime_pairs = (
        ("libgdk_pixbuf-2.0.so", "libgdk_pixbuf-2.0.so.0", "libgdk_pixbuf-2.0.so.0.4200.8"),
        ("libgio-2.0.so", "libgio-2.0.so.0", "libgio-2.0.so.0.7200.4"),
        ("libgobject-2.0.so", "libgobject-2.0.so.0", "libgobject-2.0.so.0.7200.4"),
        ("libpango-1.0.so", "libpango-1.0.so.0", "libpango-1.0.so.0.5000.6"),
        ("libpangocairo-1.0.so", "libpangocairo-1.0.so.0", "libpangocairo-1.0.so.0.5000.6"),
        ("libpangoft2-1.0.so", "libpangoft2-1.0.so.0", "libpangoft2-1.0.so.0.5000.6"),
    )
    dev_symlinks: list[Path] = []
    kept_files: list[Path] = []
    for dev_name, soname, real_name in runtime_pairs:
        real_file = _write(appdir / "usr/lib" / real_name, elf)
        soname_link = appdir / "usr/lib" / soname
        soname_link.symlink_to(real_name)
        dev_link = appdir / "usr/lib" / dev_name
        dev_link.symlink_to(soname)
        dev_symlinks.append(dev_link)
        kept_files.extend([real_file, soname_link])

    # Dereferenced -dev linker copy (regular ELF file whose versioned SONAME sibling exists
    # and whose host path belongs to librsvg2-dev).
    kept_files.append(_write(appdir / "usr/lib/librsvg-2.so.2.48.0", elf))
    rsvg_soname = appdir / "usr/lib/librsvg-2.so.2"
    rsvg_soname.symlink_to("librsvg-2.so.2.48.0")
    kept_files.append(rsvg_soname)
    rsvg_dev_copy = _write(appdir / "usr/lib/librsvg-2.so", elf)

    # Dangling unversioned symlink without a present target stays so the gate fails closed.
    dangling = appdir / "usr/lib/libmissing-target.so"
    dangling.symlink_to("libmissing-target.so.0")

    # Runtime .so modules, plugins, unversioned-SONAME runtime libs, and engine files.
    for rel in (
        "usr/lib/libdb-5.3.so",
        "usr/lib/libpulsecommon-15.99.so",
        "usr/lib/im-wayland.so",
        "usr/lib/libprintbackend-cups.so",
        "usr/lib/libpixbufloader-svg.so",
        "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-svg.so",
        "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/libpixbufloader-png.so",
        "usr/lib/gtk-3.0/3.0.0/immodules/im-wayland.so",
        "usr/lib/gtk-3.0/3.0.0/printbackends/libprintbackend-cups.so",
        "usr/lib/gio/modules/libgiognutls.so",
        "usr/lib/gstreamer-1.0/libgstvpx.so",
        "usr/lib/x86_64-linux-gnu/webkit2gtk-4.1/injected-bundle/libwebkit2gtkinjectedbundle.so",
        "usr/lib/LocalSR/engine/_internal/zlib_ng/zlib_ng.cpython-311-x86_64-linux-gnu.so",
        "usr/lib/LocalSR/engine/_internal/torch/lib/libtorch_cpu.so",
        "usr/lib/LocalSR/engine/_internal/torch/lib/libtorch_cpu.so.1",
    ):
        kept_files.append(_write(appdir / rel, elf))
    kept_files.append(_write(appdir / "usr/lib/LocalSR/engine/_internal/libkeep.a", archive))
    engine_link = appdir / "usr/lib/LocalSR/engine/_internal/libengine_alias.so"
    engine_link.symlink_to("torch/lib/libtorch_cpu.so.1")
    kept_files.append(engine_link)

    dpkg_owners = {
        "/usr/lib/x86_64-linux-gnu/libgdk_pixbuf-2.0.so": "libgdk-pixbuf-2.0-dev",
        "/usr/lib/x86_64-linux-gnu/libgio-2.0.so": "libglib2.0-dev",
        "/usr/lib/x86_64-linux-gnu/libgobject-2.0.so": "libglib2.0-dev",
        "/usr/lib/x86_64-linux-gnu/libpango-1.0.so": "libpango1.0-dev",
        "/usr/lib/x86_64-linux-gnu/libpangocairo-1.0.so": "libpango1.0-dev",
        "/usr/lib/x86_64-linux-gnu/libpangoft2-1.0.so": "libpango1.0-dev",
        "/usr/lib/x86_64-linux-gnu/librsvg-2.so": "librsvg2-dev",
        "/usr/lib/x86_64-linux-gnu/libdb-5.3.so": "libdb5.3",
    }

    def fake_run(command, **kwargs):
        if command[:2] == ["dpkg", "-S"]:
            lines = [
                f"{dpkg_owners[cand]}:amd64: {cand}" for cand in command[2:] if cand in dpkg_owners
            ]
            return argparse.Namespace(
                stdout="\n".join(lines) + ("\n" if lines else ""),
                stderr="",
                returncode=0 if lines else 1,
            )
        if command[0] == "readelf":
            target_path = Path(command[-1])
            if target_path.name == "librsvg-2.so":
                return argparse.Namespace(
                    stdout=" 0x000000000000000e (SONAME) Library soname: [librsvg-2.so.2]\n",
                    stderr="",
                    returncode=0,
                )
            return argparse.Namespace(stdout="", stderr="", returncode=0)
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(build_tauri_preview.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(build_tauri_preview.subprocess, "run", fake_run)

    removed = build_tauri_preview.prune_appdir_dev_artifacts(appdir)
    removed_rel = sorted(path.relative_to(appdir).as_posix() for path in removed)
    assert removed_rel == sorted(
        [
            "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/io-wmf.a",
            "usr/lib/gdk-pixbuf-2.0/2.10.0/loaders/io-wmf.la",
            "usr/lib/libstray.a",
            "usr/lib/libgdk_pixbuf-2.0.so",
            "usr/lib/libgio-2.0.so",
            "usr/lib/libgobject-2.0.so",
            "usr/lib/libpango-1.0.so",
            "usr/lib/libpangocairo-1.0.so",
            "usr/lib/libpangoft2-1.0.so",
            "usr/lib/librsvg-2.so",
        ]
    )
    for gone in (wmf_a, wmf_la, top_a, rsvg_dev_copy, *dev_symlinks):
        assert not gone.exists() and not gone.is_symlink(), gone
    assert dangling.is_symlink()
    for kept in kept_files:
        assert kept.exists() or kept.is_symlink(), kept

    # AppImage repack prunes -dev files before forbidden-library checks and notice staging.
    source = (ROOT / "scripts/build_tauri_preview.py").read_text(encoding="utf-8")
    repack = source.split("def _repack_linux_appimages_with_system_mksquashfs(", 1)[1]
    repack = repack.split("\ndef ", 1)[0]
    assert (
        repack.index("prune_appdir_dev_artifacts(appdir)")
        < repack.index("verify_no_forbidden_appdir_libraries(appdir)")
        < repack.index("stage_host_package_notices(appdir)")
    )


def test_prune_appdir_dev_artifacts_keeps_so_referenced_by_versioned_sibling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Pruning must never unlink libX.so when a versioned runtime sibling resolves through it."""
    appdir = tmp_path / "LocalSR.AppDir"
    usr_lib = appdir / "usr/lib"
    elf = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56

    # Case 1: unowned ELF libfoo.so with DT_SONAME=libfoo.so.1, where libfoo.so.1 -> libfoo.so.
    foo_so = _write(usr_lib / "libfoo.so", elf)
    foo_soname = usr_lib / "libfoo.so.1"
    foo_soname.symlink_to("libfoo.so")

    # Case 2: unowned symlink libbar.so -> libbar.so.1.2.3, while libbar.so.1 -> ./libbar.so.
    bar_real = _write(usr_lib / "libbar.so.1.2.3", elf)
    bar_so = usr_lib / "libbar.so"
    bar_so.symlink_to("libbar.so.1.2.3")
    bar_soname = usr_lib / "libbar.so.1"
    bar_soname.symlink_to(f".{os.sep}libbar.so")

    # Case 3: broken versioned sibling must not crash resolution.
    broken_so = _write(usr_lib / "libbroken.so", elf)
    broken_sib = usr_lib / "libbroken.so.1"
    broken_sib.symlink_to("libbroken.so.1.missing")

    # Case 4: normal -dev symlink libok.so -> libok.so.0 -> libok.so.0.1 is still pruned.
    ok_real = _write(usr_lib / "libok.so.0.1", elf)
    ok_soname = usr_lib / "libok.so.0"
    ok_soname.symlink_to("libok.so.0.1")
    ok_so = usr_lib / "libok.so"
    ok_so.symlink_to("libok.so.0")

    def fake_run(command, **kwargs):
        if command[:2] == ["dpkg", "-S"]:
            return argparse.Namespace(stdout="", stderr="", returncode=1)
        if command[0] == "readelf":
            target_path = Path(command[-1])
            if target_path.name == "libfoo.so":
                return argparse.Namespace(
                    stdout=" 0x000000000000000e (SONAME) Library soname: [libfoo.so.1]\n",
                    stderr="",
                    returncode=0,
                )
            return argparse.Namespace(stdout="", stderr="", returncode=0)
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(build_tauri_preview.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(build_tauri_preview.subprocess, "run", fake_run)

    removed = build_tauri_preview.prune_appdir_dev_artifacts(appdir)
    removed_rel = [path.relative_to(appdir).as_posix() for path in removed]

    assert removed_rel == ["usr/lib/libok.so"]
    assert foo_so.is_file() and foo_soname.exists()
    assert bar_real.is_file() and bar_so.is_symlink() and bar_soname.exists()
    assert broken_so.is_file() and broken_sib.is_symlink()
    assert ok_real.is_file() and ok_soname.exists() and not ok_so.exists()


def test_prune_appdir_dev_artifacts_keeps_unowned_unversioned_soname_symlink(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An unowned libX.so symlink whose target ELF has DT_SONAME=libX.so is a runtime link."""
    appdir = tmp_path / "LocalSR.AppDir"
    usr_lib = appdir / "usr/lib"
    elf = b"\x7fELF" + b"\x02\x01\x01\x00" + b"\x00" * 56

    real = _write(usr_lib / "libcustom.so.1", elf)
    link = usr_lib / "libcustom.so"
    link.symlink_to("libcustom.so.1")

    def fake_run(command, **kwargs):
        if command[:2] == ["dpkg", "-S"]:
            return argparse.Namespace(stdout="", stderr="", returncode=1)
        if command[0] == "readelf":
            return argparse.Namespace(
                stdout=" 0x000000000000000e (SONAME) Library soname: [libcustom.so]\n",
                stderr="",
                returncode=0,
            )
        raise AssertionError(f"unexpected command: {command}")

    monkeypatch.setattr(build_tauri_preview.shutil, "which", lambda name: f"/usr/bin/{name}")
    monkeypatch.setattr(build_tauri_preview.subprocess, "run", fake_run)

    removed = build_tauri_preview.prune_appdir_dev_artifacts(appdir)
    assert removed == []
    assert real.is_file() and link.is_symlink() and link.exists()
