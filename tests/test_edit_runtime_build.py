from __future__ import annotations

import hashlib
import importlib.util
import os
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "build_edit_runtime", ROOT / "scripts/build_edit_runtime.py"
)
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)


def fixture_archive(monkeypatch, tmp_path, entries):
    monkeypatch.setattr(build, "ROOT", tmp_path)
    monkeypatch.setitem(build.ARCHIVE_NOTICES, "fixture.zip", frozenset())
    cache = tmp_path / ".cache"
    cache.mkdir()
    archive = cache / "fixture.zip"
    with zipfile.ZipFile(archive, "w") as output:
        for name, content in entries:
            output.writestr(name, content)
    return archive, (archive.name, hashlib.sha256(archive.read_bytes()).hexdigest())


def test_only_verified_native_executables_and_libraries_are_extracted(monkeypatch, tmp_path):
    _, asset = fixture_archive(
        monkeypatch,
        tmp_path,
        [
            ("bin/sd-cli", b"fixture"),
            ("lib/native.so.1", b"library"),
            ("models/weights.gguf", b"not wanted"),
        ],
    )
    destination = tmp_path / "runtime"
    destination.mkdir()
    assert build.unpack_verified_release(asset, destination) == {"sd-cli", "native.so.1"}
    assert not (destination / "weights.gguf").exists()
    if os.name != "nt":  # Windows has no executable bit
        assert (destination / "sd-cli").stat().st_mode & 0o111


@pytest.mark.parametrize("name", ["../sd-cli", "/sd-cli", "C:\\bin\\sd-cli.exe", "..\\sd-cli.exe"])
def test_native_archives_reject_unsafe_paths(monkeypatch, tmp_path, name):
    _, asset = fixture_archive(monkeypatch, tmp_path, [(name, b"fixture")])
    destination = tmp_path / "runtime"
    destination.mkdir()
    with pytest.raises(ValueError, match="Unsafe"):
        build.unpack_verified_release(asset, destination)


def test_native_archives_reject_flattened_filename_collisions(monkeypatch, tmp_path):
    _, asset = fixture_archive(monkeypatch, tmp_path, [("a/sd-cli", b"one"), ("b/sd-cli", b"two")])
    destination = tmp_path / "runtime"
    destination.mkdir()
    with pytest.raises(ValueError, match="Duplicate"):
        build.unpack_verified_release(asset, destination)


def test_bad_download_checksum_never_installs_native_code(monkeypatch, tmp_path):
    _, asset = fixture_archive(monkeypatch, tmp_path, [("sd-cli", b"fixture")])
    monkeypatch.setattr(
        build.urllib.request,
        "urlopen",
        lambda *_args, **_kwargs: __import__("io").BytesIO(b"tampered"),
    )
    destination = tmp_path / "runtime"
    destination.mkdir()
    with pytest.raises(ValueError, match="checksum mismatch"):
        build.unpack_verified_release((asset[0], "0" * 64), destination)
    assert not list(destination.iterdir())


def test_the_source_patch_is_the_reviewed_one():
    patch = build.SOURCE_PATCH.read_bytes()
    assert hashlib.sha256(patch).hexdigest() == build.SOURCE_PATCH_SHA256
    assert b"\r\n" not in patch
    assert build.patched_files(patch) == {
        "examples/common/common.cpp",
        "examples/common/common.h",
        "examples/common/options.h",
        "src/api/generation_image.cpp",
        "src/api/generation_program.cpp",
        "src/api/options.cpp",
        "src/api/templates/image.dgl",
        "src/api/templates/image_edit.dgl",
        "src/api/templates/image_inpaint.dgl",
        "src/config.cpp",
        "src/config.h",
        "src/dgl/bindings/arguments.cpp",
        "src/dgl/bindings/registration.cpp",
        "src/dgl/ops/sampling.cpp",
        "src/dgl/ops/sampling.h",
    }
    # It adds the two options and changes nothing without them.
    text = patch.decode("utf-8")
    assert '"--cond-file"' in text and '"--one-step"' in text


def _git(source, *args):
    import subprocess

    subprocess.run(["git", "-C", str(source), *args], check=True, capture_output=True)


@pytest.fixture
def source_tree(monkeypatch, tmp_path):
    """A pinned checkout of two files and a patch that changes one of them."""
    source = tmp_path / "sd-src"
    (source / "src").mkdir(parents=True)
    (source / "src/engine.cpp").write_text("int one_step = 0;\n", encoding="utf-8")
    (source / "README.md").write_text("upstream\n", encoding="utf-8")
    _git(source, "init", "-q")
    _git(source, "add", ".")
    _git(source, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "pinned")
    patch = tmp_path / "change.patch"
    patch.write_bytes(
        b"A description before the diff, as LocalSR's patch has.\n\n"
        b"diff --git a/src/engine.cpp b/src/engine.cpp\n"
        b"--- a/src/engine.cpp\n+++ b/src/engine.cpp\n"
        b"@@ -1 +1 @@\n-int one_step = 0;\n+int one_step = 1;\n"
    )
    monkeypatch.setattr(build, "SOURCE_PATCH", patch)
    monkeypatch.setattr(
        build, "SOURCE_PATCH_SHA256", hashlib.sha256(patch.read_bytes()).hexdigest()
    )
    return source


def test_the_patch_is_applied_once_and_kept(source_tree):
    digest = build.apply_source_patch(source_tree)
    assert digest == build.SOURCE_PATCH_SHA256
    assert (source_tree / "src/engine.cpp").read_text() == "int one_step = 1;\n"
    # A cached checkout that has it already is used as it is.
    assert build.apply_source_patch(source_tree) == digest
    assert (source_tree / "src/engine.cpp").read_text() == "int one_step = 1;\n"


def test_a_checkout_with_other_changes_is_refused(source_tree):
    (source_tree / "README.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(ValueError, match="other changes"):
        build.apply_source_patch(source_tree)
    _git(source_tree, "checkout", "--", "README.md")
    (source_tree / "src/engine.cpp").write_text("int one_step = 2;\n", encoding="utf-8")
    with pytest.raises(ValueError, match="other changes"):
        build.apply_source_patch(source_tree)


def test_a_patch_that_is_not_the_reviewed_one_is_never_applied(monkeypatch, source_tree):
    monkeypatch.setattr(build, "SOURCE_PATCH_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="reviewed digest"):
        build.apply_source_patch(source_tree)
    assert (source_tree / "src/engine.cpp").read_text() == "int one_step = 0;\n"


def test_a_patched_runtime_names_its_patch(tmp_path):
    source = tmp_path / "source"
    for relative in (
        "LICENSE",
        "ggml/LICENSE",
        "thirdparty/oniguruma/COPYING",
        "thirdparty/utf8proc/LICENSE.md",
        "thirdparty/LICENSE.darts_clone.txt",
        *(
            f"thirdparty/{name}"
            for name in (
                "miniz.h",
                "zip.h",
                "zip.c",
                "stb_image.h",
                "stb_image_write.h",
                "json.hpp",
            )
        ),
    ):
        (source / relative).parent.mkdir(parents=True, exist_ok=True)
        (source / relative).write_text("notice\n", encoding="utf-8")
    patched, prebuilt = tmp_path / "patched", tmp_path / "prebuilt"
    for destination in (patched, prebuilt):
        destination.mkdir()
    build.write_notices(source, patched, build.REVISION, "MPS", "ab" * 32)
    build.write_notices(source, prebuilt, build.REVISION, "CUDA")
    import json

    assert json.loads((patched / "runtime.json").read_text())["patch_sha256"] == "ab" * 32
    assert "patch_sha256" not in json.loads((prebuilt / "runtime.json").read_text())
    assert build.SOURCE_PATCH.name in (patched / "SOURCE-NOTICES.txt").read_text()
    assert "Modified by LocalSR" not in (prebuilt / "SOURCE-NOTICES.txt").read_text()


def test_prebuilt_edit_runtime_includes_libwebp_and_libwebm_notices(tmp_path):
    source = tmp_path / "source"
    for relative in (
        "LICENSE",
        "ggml/LICENSE",
        "thirdparty/oniguruma/COPYING",
        "thirdparty/utf8proc/LICENSE.md",
        "thirdparty/LICENSE.darts_clone.txt",
        "thirdparty/libwebp/COPYING",
        "thirdparty/libwebp/PATENTS",
        "thirdparty/libwebm/LICENSE.TXT",
        "thirdparty/libwebm/PATENTS.TXT",
        *(
            f"thirdparty/{name}"
            for name in (
                "miniz.h",
                "zip.h",
                "zip.c",
                "stb_image.h",
                "stb_image_write.h",
                "json.hpp",
            )
        ),
    ):
        (source / relative).parent.mkdir(parents=True, exist_ok=True)
        (source / relative).write_text(f"notice for {relative}\n", encoding="utf-8")
    destination = tmp_path / "prebuilt"
    destination.mkdir()
    build.write_notices(
        source,
        destination,
        build.REVISION,
        "CUDA",
        archive_notices=build.ARCHIVE_NOTICES["sd-master-f036d77-bin-win-cuda12-x64.zip"],
    )

    for copied in (
        "thirdparty-libwebp-COPYING",
        "thirdparty-libwebp-PATENTS",
        "thirdparty-libwebm-LICENSE.TXT",
        "thirdparty-libwebm-PATENTS.TXT",
    ):
        assert (destination / copied).is_file(), f"missing bundled notice {copied}"
    summary = (destination / "SOURCE-NOTICES.txt").read_text(encoding="utf-8")
    assert "libwebp" in summary and "libwebm" in summary
    assert "BoringSSL (Apache-2.0, boringssl.txt)" in summary and "cpp-httplib (MIT)" in summary
    assert "CUTLASS kernels (BSD-3-Clause, cutlass.txt)" in summary


# The licence notices each pinned upstream archive carries, read from the archives at
# f036d77 (24 Dec): upstream's Windows build links BoringSSL into sd-cli.exe and, for
# cuda12, CUTLASS into stable-diffusion.dll, and packs their licences beside them.
NOTICE_HEADINGS = {
    "boringssl.txt": "## BoringSSL Apache-2.0 notice",
    "cutlass.txt": "## CUTLASS BSD-3-Clause notice",
    "ggml.txt": "- **Native image-editing runtime**",
    "stable-diffusion.cpp.txt": "- **Native image-editing runtime**",
    "libwebm.txt": "## libwebp and libwebm BSD-3-Clause and Additional IP Rights Grant notices",
    "libwebp.txt": "## libwebp and libwebm BSD-3-Clause and Additional IP Rights Grant notices",
}


def test_windows_archives_keep_their_licence_notices(monkeypatch, tmp_path):
    _, asset = fixture_archive(
        monkeypatch,
        tmp_path,
        [
            ("sd-cli.exe", b"fixture"),
            ("stable-diffusion.dll", b"library"),
            ("boringssl.txt", b"BoringSSL licence"),
            ("cutlass.txt", b"CUTLASS licence"),
            ("start-server.bat", b"not wanted"),
        ],
    )
    monkeypatch.setitem(
        build.ARCHIVE_NOTICES, asset[0], frozenset({"boringssl.txt", "cutlass.txt"})
    )
    destination = tmp_path / "runtime"
    destination.mkdir()
    build.unpack_verified_release(asset, destination)
    assert (destination / "boringssl.txt").read_bytes() == b"BoringSSL licence"
    assert (destination / "cutlass.txt").read_bytes() == b"CUTLASS licence"
    assert not (destination / "start-server.bat").exists()


@pytest.mark.parametrize(
    ("entries", "message"),
    [
        ([("sd-cli.exe", b"x")], "boringssl.txt"),
        ([("sd-cli.exe", b"x"), ("boringssl.txt", b"l"), ("new.txt", b"l")], "new.txt"),
    ],
)
def test_an_archive_whose_notices_changed_is_refused(monkeypatch, tmp_path, entries, message):
    _, asset = fixture_archive(monkeypatch, tmp_path, entries)
    monkeypatch.setitem(build.ARCHIVE_NOTICES, asset[0], frozenset({"boringssl.txt"}))
    destination = tmp_path / "runtime"
    destination.mkdir()
    with pytest.raises(ValueError, match=message):
        build.unpack_verified_release(asset, destination)


def test_an_archive_without_a_reviewed_notice_list_is_refused(monkeypatch, tmp_path):
    _, asset = fixture_archive(monkeypatch, tmp_path, [("sd-cli.exe", b"x")])
    monkeypatch.delitem(build.ARCHIVE_NOTICES, asset[0], raising=False)
    destination = tmp_path / "runtime"
    destination.mkdir()
    with pytest.raises(ValueError, match="notice list"):
        build.unpack_verified_release(asset, destination)


def test_every_pinned_archive_names_its_notices_and_they_are_documented():
    import json

    pinned = {name for name, _ in build.PREBUILT.values()} | {build.WINDOWS_CUDA_RUNTIME[0]}
    assert pinned <= set(build.ARCHIVE_NOTICES)
    for (_, backend), (name, _) in build.PREBUILT.items():
        notices = build.ARCHIVE_NOTICES[name]
        # sd-cli.exe links BoringSSL statically in every upstream Windows build.
        assert "boringssl.txt" in notices, name
        assert ("cutlass.txt" in notices) == (backend == "CUDA"), name
    assert build.ARCHIVE_NOTICES[build.WINDOWS_CUDA_RUNTIME[0]] == frozenset()
    text = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    for notices in build.ARCHIVE_NOTICES.values():
        for notice in notices:
            assert NOTICE_HEADINGS[notice] in text, notice
    # The BoringSSL and CUTLASS texts are quoted from the archives, not paraphrased.
    assert "Licenses for support code" in text and "Copyright (c) 2009 The Go Authors" in text
    assert "Copyright (c) 2017 - 2025 NVIDIA CORPORATION & AFFILIATES" in text
    assert "Copyright (c) 2017 yhirose" in text

    entries = {
        entry["id"]: entry
        for entry in json.loads(
            (ROOT / "packaging/third-party/binaries.json").read_text(encoding="utf-8")
        )["entries"]
    }
    sd_cli = entries["edit-runtime-sd-cli-windows"]
    assert sd_cli["platforms"] == ["windows"]
    assert "Apache-2.0" in sd_cli["licence"] and "BoringSSL" in sd_cli["component"]
    # The package gate (--check-notices) then fails if the copied licence is missing.
    assert sd_cli["notice"] == "engine/_internal/edit/boringssl.txt"
    library = entries["edit-runtime-sd-library-windows"]
    assert "BSD-3-Clause" in library["licence"] and "CUTLASS" in library["component"]
    assert library["notice"] == "THIRD_PARTY_NOTICES.md#CUTLASS BSD-3-Clause notice"
