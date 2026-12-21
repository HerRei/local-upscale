"""Issue #181: the media runtime build in a uv venv and behind a certificate Python cannot verify."""

import base64
import csv
import hashlib
import io
import ssl
import subprocess
import sys
import tarfile
import urllib.error
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packaging" / "ffmpeg"))
sys.path.insert(0, str(ROOT / "scripts"))
import build_lgpl_media as media  # noqa: E402
import install_media_runtime as installer  # noqa: E402


def _certificate_error(*_args, **_kwargs):
    raise urllib.error.URLError(
        ssl.SSLCertVerificationError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed")
    )


def test_download_falls_back_to_curl_only_for_certificate_errors(monkeypatch, tmp_path):
    partial = tmp_path / "opus.tar.gz.part"
    calls = []

    def curl(command, **kwargs):
        calls.append(command)
        Path(command[command.index("-o") + 1]).write_bytes(b"archive")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(media.urllib.request, "urlopen", _certificate_error)
    monkeypatch.setattr(media.shutil, "which", lambda name: "/usr/bin/curl")
    monkeypatch.setattr(media.subprocess, "run", curl)
    media._download("https://downloads.xiph.org/releases/opus/opus.tar.gz", partial)
    assert partial.read_bytes() == b"archive"
    assert calls[0][0] == "/usr/bin/curl" and "=https" in calls[0]

    def refused(*_args, **_kwargs):
        raise urllib.error.URLError(ConnectionRefusedError("refused"))

    monkeypatch.setattr(media.urllib.request, "urlopen", refused)
    calls.clear()
    with pytest.raises(OSError):
        media._download("https://example.invalid/a.tar.gz", partial)
    assert calls == []


def test_fetch_source_still_rejects_a_curl_download_with_the_wrong_digest(monkeypatch, tmp_path):
    monkeypatch.setattr(media.urllib.request, "urlopen", _certificate_error)
    monkeypatch.setattr(media.shutil, "which", lambda name: "/usr/bin/curl")

    def curl(command, **kwargs):
        Path(command[command.index("-o") + 1]).write_bytes(b"tampered")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(media.subprocess, "run", curl)
    entry = {
        "name": "opus",
        "filename": "opus.tar.gz",
        "url": "https://downloads.xiph.org/opus.tar.gz",
        "sha256": "0" * 64,
    }
    with pytest.raises(media.BuildError, match="SHA-256"):
        media.fetch_source(entry, tmp_path)
    assert not (tmp_path / "opus.tar.gz").exists()


def test_pip_install_uses_uv_when_the_venv_has_no_pip(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1, b"", b"No module named pip")

    monkeypatch.setattr(installer.subprocess, "run", run)
    monkeypatch.setattr(installer, "run", lambda command, **kwargs: commands.append(command))
    monkeypatch.setattr(installer.shutil, "which", lambda name: "/opt/homebrew/bin/uv")
    installer.pip_install("/venv/bin/python", "--no-deps", "--force-reinstall", "av.whl")
    assert commands[-1] == [
        "/opt/homebrew/bin/uv",
        "pip",
        "install",
        "--python",
        "/venv/bin/python",
        "--no-deps",
        "--reinstall",
        "av.whl",
    ]


def _make_tar_gz(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return path


def _make_minimal_av_wheel(path: Path) -> Path:
    entries = {
        "av/__init__.py": b"__version__ = '18.1.0'\n",
        "av-18.1.0.dist-info/METADATA": b"Metadata-Version: 2.1\nName: av\nVersion: 18.1.0\n",
        "av-18.1.0.dist-info/licenses/LICENSE.txt": b"PyAV BSD-3-Clause\n",
    }
    rows = []
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as wheel:
        for name, data in entries.items():
            wheel.writestr(name, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
            rows.append(f"{name},sha256={digest},{len(data)}\n")
        rows.append("av-18.1.0.dist-info/RECORD,,\n")
        wheel.writestr("av-18.1.0.dist-info/RECORD", "".join(rows).encode("utf-8"))
    return path


def test_bundle_wheel_licenses_closes_the_wheel_before_replacing_it(tmp_path: Path, monkeypatch):
    # Windows cannot replace a file that is still open (the release build runs this on Windows),
    # so the source wheel must be closed before the rewritten copy takes its name.
    wheel = _make_minimal_av_wheel(tmp_path / "av-0-cp311-cp311-win_amd64.whl")
    opened: list[tuple[Path, zipfile.ZipFile]] = []
    real_zip = zipfile.ZipFile

    class Tracking(real_zip):
        def __init__(self, file, *args, **kwargs):
            super().__init__(file, *args, **kwargs)
            opened.append((Path(file), self))

    real_replace = Path.replace

    def replace_only_closed(self, target):
        still_open = [z for path, z in opened if path == Path(target) and z.fp is not None]
        assert not still_open, "the wheel is still open while it is replaced"
        return real_replace(self, target)

    monkeypatch.setattr(media.zipfile, "ZipFile", Tracking)
    monkeypatch.setattr(Path, "replace", replace_only_closed)
    media.bundle_wheel_licenses(wheel, {"COPYING.opus": b"Opus BSD-3-Clause\n"})
    monkeypatch.undo()
    with zipfile.ZipFile(wheel) as done:
        assert any(n.endswith("/licenses/COPYING.opus") for n in done.namelist())


def test_bundle_wheel_licenses_embeds_codec_and_winpthreads_texts_and_updates_record(
    tmp_path: Path,
):
    import build_source_bundle

    archives = {
        "dav1d": _make_tar_gz(
            tmp_path / "dav1d.tar.gz",
            {
                "dav1d-1.5.3/COPYING": b"dav1d BSD-2-Clause\n",
                "dav1d-1.5.3/doc/PATENTS": b"AOM Patent License 1.0 (dav1d)\n",
            },
        ),
        "svt-av1": _make_tar_gz(
            tmp_path / "svt-av1.tar.gz",
            {
                "SVT-AV1-v4.1.0/LICENSE.md": b"SVT-AV1 BSD-3-Clause-Clear\n",
                "SVT-AV1-v4.1.0/PATENTS.md": b"AOM Patent License 1.0 (svt-av1)\n",
            },
        ),
        "libvpx": _make_tar_gz(
            tmp_path / "libvpx.tar.gz",
            {
                "libvpx-1.16.0/LICENSE": b"libvpx BSD-3-Clause\n",
                "libvpx-1.16.0/PATENTS": b"WebM Additional IP Rights Grant\n",
            },
        ),
        "opus": _make_tar_gz(
            tmp_path / "opus.tar.gz",
            {
                "opus-1.6.1/COPYING": b"Opus BSD-3-Clause + IPR\n",
            },
        ),
    }
    winpthreads = tmp_path / "winpthreads-COPYING"
    winpthreads.write_bytes(b"mingw-w64 winpthreads MIT + Lockless BSD-3\n")

    notices = media.collect_bundled_licenses(archives, winpthreads_copying=winpthreads)
    expected = {
        "COPYING.dav1d": b"dav1d BSD-2-Clause\n",
        "LICENSE.dav1d-PATENTS": b"AOM Patent License 1.0 (dav1d)\n",
        "LICENSE.svt-av1.md": b"SVT-AV1 BSD-3-Clause-Clear\n",
        "LICENSE.svt-av1-PATENTS.md": b"AOM Patent License 1.0 (svt-av1)\n",
        "LICENSE.libvpx": b"libvpx BSD-3-Clause\n",
        "LICENSE.libvpx-PATENTS": b"WebM Additional IP Rights Grant\n",
        "COPYING.opus": b"Opus BSD-3-Clause + IPR\n",
        "COPYING.winpthreads": b"mingw-w64 winpthreads MIT + Lockless BSD-3\n",
    }
    assert notices == expected
    # Every embedded filename must be picked up by build_source_bundle.collect_licenses.
    for filename in notices:
        assert build_source_bundle.LICENSE_NAMES.match(filename), filename

    wheel = _make_minimal_av_wheel(tmp_path / "av-18.1.0-cp311-cp311-win_amd64.whl")
    media.bundle_wheel_licenses(wheel, notices)

    with zipfile.ZipFile(wheel, "r") as zf:
        assert zf.read("av-18.1.0.dist-info/licenses/LICENSE.txt") == b"PyAV BSD-3-Clause\n"
        record_text = zf.read("av-18.1.0.dist-info/RECORD").decode("utf-8")
        record = {row[0]: (row[1], row[2]) for row in csv.reader(io.StringIO(record_text))}
        assert record["av-18.1.0.dist-info/RECORD"] == ("", "")
        for filename, expected_bytes in expected.items():
            member = f"av-18.1.0.dist-info/licenses/{filename}"
            assert zf.read(member) == expected_bytes
            expected_digest = (
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(expected_bytes).digest())
                .rstrip(b"=")
                .decode()
            )
            assert record[member] == (expected_digest, str(len(expected_bytes)))


def test_collect_bundled_licenses_fails_closed_when_notice_missing(tmp_path: Path):
    archives = {
        "dav1d": _make_tar_gz(tmp_path / "dav1d.tar.gz", {"dav1d-1.5.3/README.md": b"no license"}),
        "svt-av1": _make_tar_gz(
            tmp_path / "svt-av1.tar.gz",
            {"SVT-AV1-v4.1.0/LICENSE.md": b"a", "SVT-AV1-v4.1.0/PATENTS.md": b"b"},
        ),
        "libvpx": _make_tar_gz(
            tmp_path / "libvpx.tar.gz",
            {"libvpx-1.16.0/LICENSE": b"a", "libvpx-1.16.0/PATENTS": b"b"},
        ),
        "opus": _make_tar_gz(tmp_path / "opus.tar.gz", {"opus-1.6.1/COPYING": b"a"}),
    }
    with pytest.raises(media.BuildError, match="dav1d"):
        media.collect_bundled_licenses(archives)

    archives["dav1d"] = _make_tar_gz(
        tmp_path / "dav1d.tar.gz",
        {"dav1d-1.5.3/COPYING": b"a", "dav1d-1.5.3/doc/PATENTS": b"b"},
    )
    missing_winpthreads = tmp_path / "does-not-exist"
    with pytest.raises(media.BuildError, match="winpthreads"):
        media.collect_bundled_licenses(archives, winpthreads_copying=missing_winpthreads)


def test_find_msys2_winpthreads_copying_checks_both_package_paths(tmp_path: Path):
    with pytest.raises(media.BuildError, match="winpthreads COPYING"):
        media.find_msys2_winpthreads_copying(tmp_path, "ucrt64")

    fallback = tmp_path / "ucrt64" / "share" / "licenses" / "winpthreads" / "COPYING"
    fallback.parent.mkdir(parents=True)
    fallback.write_text("fallback")
    assert media.find_msys2_winpthreads_copying(tmp_path, "ucrt64") == fallback

    primary = tmp_path / "ucrt64" / "share" / "licenses" / "libwinpthread" / "COPYING"
    primary.parent.mkdir(parents=True)
    primary.write_text("primary")
    assert media.find_msys2_winpthreads_copying(tmp_path, "ucrt64") == primary


def test_clean_pyav_build_matches_the_locked_pyav_version():
    """The LGPL media runtime replaces the PyPI wheel in every package, so its PyAV pin
    must follow the lock files: PyAV 18.1.0 was yanked (double free when decoding audio
    with custom channel layouts) but kept shipping through this build after the locks
    moved to 18.1.1."""
    import json
    import re
    import tomllib

    uv_lock = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked = {pkg["version"] for pkg in uv_lock["package"] if pkg["name"] == "av"}
    for lock_path in sorted((ROOT / "requirements" / "locks").glob("*.txt")):
        match = re.search(r"^av==([^\s\\]+)", lock_path.read_text(encoding="utf-8"), re.MULTILINE)
        assert match is not None, f"av pin missing from {lock_path.name}"
        locked.add(match.group(1))
    assert len(locked) == 1, f"lock files disagree on av: {sorted(locked)}"
    version = locked.pop()

    assert media.PYAV_VERSION == version
    sources = json.loads((ROOT / "packaging/ffmpeg/sources.json").read_text(encoding="utf-8"))
    pyav = [entry for entry in sources["sources"] if entry["name"] == "pyav"]
    assert len(pyav) == 1
    assert pyav[0]["version"] == version
    assert pyav[0]["filename"] == f"av-{version}.tar.gz"
    assert pyav[0]["url"].rsplit("/", 1)[-1] == f"av-{version}.tar.gz"


def test_darwin_x86_64_ffmpeg_configure_adds_arch_flag_and_leaves_arm64_unchanged():
    x86_args = media.ffmpeg_configure_args("/prefix", {}, "Darwin", arch="x86_64")
    flag = f"-mmacosx-version-min={media.MACOS_DEPLOYMENT_TARGET}"
    assert f"--extra-cflags={flag} -arch x86_64" in x86_args
    assert f"--extra-ldflags={flag} -arch x86_64 -Wl,-dead_strip_dylibs" in x86_args

    arm_args = media.ffmpeg_configure_args("/prefix", {}, "Darwin", arch="arm64")
    assert f"--extra-cflags={flag}" in arm_args
    assert f"--extra-ldflags={flag} -Wl,-dead_strip_dylibs" in arm_args
    assert not any("-arch x86_64" in arg for arg in arm_args)


def test_darwin_x86_64_dav1d_passes_meson_cross_file_and_libvpx_sets_x86_64_target(
    tmp_path: Path, monkeypatch
):
    import argparse
    import json

    def make_builder(machine: str, subdir: str):
        monkeypatch.setattr(media.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(media.platform, "machine", lambda: machine)
        args = argparse.Namespace(
            work_dir=tmp_path / subdir / "work",
            output_dir=tmp_path / subdir / "dist",
            source_cache=tmp_path / subdir / "cache",
            jobs=2,
        )
        builder = media.Builder(args)
        builder.archives["dav1d"] = tmp_path / "dav1d.tar.bz2"
        builder.archives["libvpx"] = tmp_path / "libvpx.tar.gz"
        return builder

    x86_commands: list[list[str]] = []
    builder = make_builder("x86_64", "x86")
    builder.work.mkdir(parents=True)

    def fake_extract(_archive: Path, destination: Path) -> Path:
        destination.mkdir(parents=True, exist_ok=True)
        return destination

    monkeypatch.setattr(media, "extract_fresh", fake_extract)
    monkeypatch.setattr(builder, "sh", lambda cmd, **kwargs: x86_commands.append(list(cmd)) or "")
    monkeypatch.setattr(builder, "fix_install_names", lambda: None)

    builder.build_dav1d()
    meson_cmd = x86_commands[0]
    assert meson_cmd[:2] == ["meson", "setup"]
    assert "--cross-file" in meson_cmd
    cross_file = Path(meson_cmd[meson_cmd.index("--cross-file") + 1])
    assert cross_file.is_file()
    cross_text = cross_file.read_text(encoding="utf-8")
    assert "c = ['clang', '-arch', 'x86_64']" in cross_text
    assert "cpu_family = 'x86_64'" in cross_text
    dav1d_stamp = json.loads((builder.stamps / "dav1d.json").read_text(encoding="utf-8"))
    assert dav1d_stamp["machine"] == "x86_64"

    x86_commands.clear()
    builder.build_libvpx()
    vpx_cmd = x86_commands[0]
    assert "--target=x86_64-darwin25-gcc" in vpx_cmd

    # arm64 remains unchanged: no Meson cross-file and arm64 libvpx target.
    arm_commands: list[list[str]] = []
    arm_builder = make_builder("arm64", "arm")
    arm_builder.work.mkdir(parents=True)
    monkeypatch.setattr(arm_builder, "sh", lambda cmd, **kw: arm_commands.append(list(cmd)) or "")
    monkeypatch.setattr(arm_builder, "fix_install_names", lambda: None)

    arm_builder.build_dav1d()
    assert "--cross-file" not in arm_commands[0]
    arm_commands.clear()
    arm_builder.build_libvpx()
    assert "--target=arm64-darwin25-gcc" in arm_commands[0]


def test_amf_header_source_bundle_excludes_precompiled_samples(tmp_path):
    files = {
        "AMF-test/LICENSE.txt": b"MIT",
        "AMF-test/amf/public/include/core/Version.h": b"header",
        "AMF-test/Thirdparty/ffmpeg/avcodec.dll": b"not redistributable",
    }
    upstream = tmp_path / "AMF-test.tar.gz"
    with tarfile.open(upstream, "w:gz") as archive:
        for name, data in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    expected = tmp_path / "expected.tar"
    with tarfile.open(expected, "w", format=tarfile.GNU_FORMAT) as archive:
        for name in sorted(name for name in files if "Thirdparty" not in name):
            data = files[name]
            member = tarfile.TarInfo(name)
            member.mode = 0o644
            member.size = len(data)
            archive.addfile(member, io.BytesIO(data))
    entry = {
        "name": "amf",
        "filename": "headers.tar",
        "upstream_filename": upstream.name,
        "upstream_sha256": media.sha256_file(upstream),
        "sha256": media.sha256_file(expected),
    }
    built = media.fetch_amf_headers(entry, tmp_path)
    with tarfile.open(built) as archive:
        assert set(archive.getnames()) == {
            "AMF-test/LICENSE.txt",
            "AMF-test/amf/public/include/core/Version.h",
        }
    # Rebuild from corresponding-source without the upstream package.
    upstream.unlink()
    assert media.fetch_amf_headers(entry, tmp_path) == built


@pytest.mark.parametrize("system", ["Windows", "Linux"])
def test_libvpl_dispatcher_guard_and_corresponding_source(tmp_path, monkeypatch, system):
    import argparse
    import json

    monkeypatch.setattr(media.platform, "system", lambda: system)
    monkeypatch.setattr(media.platform, "machine", lambda: "x86_64")
    builder = media.Builder(
        argparse.Namespace(
            work_dir=tmp_path / "work",
            output_dir=tmp_path / "dist",
            source_cache=tmp_path / "cache",
            jobs=1,
            enable_hw_codecs=True,
        )
    )
    # The actual libvpl 2.16.0 patch context, including the problematic fallback.
    relative = "libvpl/src/windows/mfx_dispatcher_defs.h"
    original = (
        "#define MAX_PLUGIN_PATH 4096\n"
        "#define MAX_PLUGIN_NAME 4096\n"
        "\n"
        "#if _MSC_VER < 1400\n"
        "    #define wcscpy_s(to, to_size, from) \\\n"
        "        (void)(to_size);                \\\n"
        "        wcscpy(to, from)\n"
        "#endif\n"
    )
    patched = original.replace("#if _MSC_VER < 1400", "#if defined(_MSC_VER) && _MSC_VER < 1400")
    archive = _make_tar_gz(
        tmp_path / "libvpl.tar.gz", {f"libvpl-2.16.0/{relative}": original.encode()}
    )
    builder.sources = {
        "libvpl": {**builder.sources["libvpl"], "sha256": media.sha256_file(archive)}
    }
    builder.archives = {"libvpl": archive}
    options = ["-DBUILD_TESTS=OFF"]
    calls = []

    def cmake(command, *, cwd, **kwargs):
        calls.append(command)
        assert (cwd / relative).read_text() == (patched if system == "Windows" else original)
        return ""

    monkeypatch.setattr(builder, "sh", cmake)
    builder.build_cmake_package("libvpl", options)
    assert len(calls) == 3
    builder.build_cmake_package("libvpl", options)
    assert len(calls) == 3  # Patched inputs are cached too.
    if system == "Windows":
        # An old successful package stamp must not bypass the Windows patch.
        builder.write_stamp(
            "libvpl",
            {
                "sha256": media.sha256_file(archive),
                "options": options,
                "common": builder.cmake_common(),
            },
        )
        builder.build_cmake_package("libvpl", options)
        assert len(calls) == 6
    with tarfile.open(archive) as source:
        assert source.extractfile(f"libvpl-2.16.0/{relative}").read() == original.encode()

    monkeypatch.setattr(builder, "build_tool_versions", lambda: {})
    builder.output.mkdir()
    wheel = _make_minimal_av_wheel(builder.output / "av.whl")
    builder.write_outputs(
        wheel,
        {
            "library_meta": {},
            "av_version": "test",
            "ffmpeg_version_info": "test",
            "library_versions": {},
            "codecs_available": [],
        },
    )
    corresponding = builder.output / "corresponding-source"
    manifest = json.loads((builder.output / "manifest.json").read_text())
    if system == "Windows":
        patch = builder.sources["libvpl"]["windows_patch"]
        assert manifest["patches"] == [patch]
        patch_file = corresponding / patch["filename"]
        assert media.sha256_file(patch_file) == patch["sha256"]
        assert patch["url"] in (corresponding / "README.md").read_text()
        # The bundled patch can rebuild the same guarded header from the pristine archive.
        rebuild = media.extract_fresh(corresponding / archive.name, tmp_path / "rebuild")
        subprocess.run(["git", "apply", str(patch_file)], cwd=rebuild, check=True)
        assert (rebuild / relative).read_text() == patched
    else:
        assert manifest["patches"] == []
        assert not list(corresponding.glob("*.patch"))
