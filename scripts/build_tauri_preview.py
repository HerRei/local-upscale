#!/usr/bin/env python3
"""Build the LocalSR desktop app without changing the existing release artifacts."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.metadata
import importlib.util
import json
import os
import platform
import re
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DESKTOP = ROOT / "desktop"
BUILD_ROOT = ROOT / "build" / "tauri-preview"
WORKER_DIST = BUILD_ROOT / "worker-dist"
WORKER_WORK = BUILD_ROOT / "worker-build"
ENGINE_DIR = WORKER_DIST / "engine"
CONFIG_PATH = BUILD_ROOT / "tauri-worker.conf.json"
LINUXDEPLOY_SYSTEM_LIB = Path("/usr/local/lib")
LINUXDEPLOY_DRIVER_LIBRARIES = (
    "libcuda.so.1",
    "libnvidia-ml.so.1",
    "libze_loader.so.1",
    "librdmacm.so.1",
    "libibverbs.so.1",
)
LINUX_APPIMAGE_PAYLOAD_COMPRESSOR = "gzip"
APPIMAGE_HOMEPAGE = "https://localsr.com"
APPIMAGE_NAME = "LocalSR"
APPIMAGE_UPDATE_URL = "https://github.com/HerRei/local-upscale/releases"
APPIMAGE_RUNTIME_PIN = ROOT / "packaging" / "linux" / "appimage-runtime.json"
CPU_APPIMAGE_UPDATE_INFO = (
    "gh-releases-zsync|HerRei|local-upscale|latest|*linux*cpu*.AppImage.zsync"
)
# WebKitGTK plays media through GStreamer. Only plugins for royalty-free or
# patent-expired formats and generic plumbing are distributed; libav, x264,
# openh264, AAC and similar plugins pulled in from the build host are removed.
# Tauri 2.13.0's libgsttauriasset.so ("tauriasset") is also intentionally omitted
# from both AppImage and .deb: on Linux, LocalSR serves every <video> and <audio>
# stream over its loopback HTTP MediaServer (desktop/src-tauri/src/media_server.rs)
# rather than asset://, still images use WebKitGTK's custom URI scheme handler
# (not GStreamer), and libgsttauriasset.so opens asset:// paths directly via
# File::open without checking assetProtocol.scope.
# See packaging/ffmpeg/codec-policy.json.
LINUX_GSTREAMER_PLUGIN_ALLOWLIST = frozenset(
    {
        "alsa",
        "app",
        "audioconvert",
        "audiomixer",
        "audioparsers",
        "audiorate",
        "audioresample",
        "autodetect",
        "coreelements",
        "coretracers",
        "dav1d",
        "deinterlace",
        "flac",
        "gio",
        "imagefreeze",
        "interleave",
        "isomp4",
        "jpeg",
        "matroska",
        "mpg123",
        "ogg",
        "opengl",
        "opus",
        "pbtypes",
        "playback",
        "png",
        "pulseaudio",
        "rawparse",
        "subparse",
        "theora",
        "typefindfunctions",
        "videoconvertscale",
        "videoconvert",
        "videofilter",
        "videorate",
        "videoscale",
        "volume",
        "vorbis",
        "vpx",
        "wavparse",
    }
)
# Host libraries that only patent-encumbered GStreamer plugins pull into usr/lib.
LINUX_FORBIDDEN_HOST_MEDIA_LIBRARIES = (
    "libavcodec",
    "libavformat",
    "libavfilter",
    "libavutil",
    "libavdevice",
    "libswscale",
    "libswresample",
    "libpostproc",
    "libx264",
    "libx265",
    "libopenh264",
    "libfdk-aac",
    "libfaad",
    "liba52",
    "libmpeg2",
    "libdvdread",
    "libxvidcore",
    "libopencore-amr",
    "libvo-amrwbenc",
    "libtwolame",
    "libdca",
    "libde265",
)
# gdk-pixbuf loaders the AppImage drops. The web view decodes its images with WebKit's own
# decoders, and GTK itself only loads PNG and SVG icons; the TIFF loader is what pulls
# libtiff5 and libjbig0 (GPL-2+) into the AppDir. The engine reads TIFF through its own
# Python stack, which this does not touch.
LINUX_DROPPED_PIXBUF_LOADERS = ("libpixbufloader-tiff.so",)
# Where scripts/build_webkitgtk.sh install puts the pinned WebKitGTK's licence files (its
# notice_dir); the AppDir gets a copy at the same path under usr/share/doc.
WEBKITGTK_NOTICE_DIR = Path("/usr/share/doc/webkitgtk-localsr")
# The licence page of the Windows installers, also installed and put in the portable zips: LocalSR
# is AGPL-3.0-only, third-party parts keep their licences, and the end-user terms Microsoft's
# Visual C++ runtime licence requires (THIRD_PARTY_NOTICES.md, Microsoft Visual C++ runtime).
WINDOWS_LICENCE_TERMS = ROOT / "packaging" / "windows" / "LICENSE-WINDOWS.txt"
# GPL-only host libraries that must never be in an AppImage, whatever pulls them in (the dpkg
# gate refuses their packages too: scripts/verify_shipped_binaries.py FORBIDDEN_DPKG_PACKAGES).
LINUX_FORBIDDEN_APPDIR_LIBRARY = re.compile(r"^lib(?:jbig|slang|caca|gpm|aa)\.so(?:\.|$)")
# Mesa is supplied by the host. Bundling older Wayland libraries alongside it
# makes WebKit abort on newer desktops with EGL_BAD_PARAMETER. These must come
# from the same host graphics stack (reproduced on Fedora / RX 9060 XT).
LINUXDEPLOY_HOST_GRAPHICS_LIBRARIES = (
    "libwayland-client.so.0",
    "libwayland-cursor.so.0",
    "libwayland-egl.so.1",
    "libwayland-server.so.0",
)
# Mesa's libgallium loads libLLVM, which loads libedit, which loads ncurses. In the AppImage
# those resolve from the bundle first, and a bundled ncurses older than the host's Mesa stack
# expects fails with "undefined symbol: _nc_tiparm"; Mesa cannot start and WebKit aborts (#203).
# Every supported desktop distro ships these, so they always come from the host.
LINUXDEPLOY_HOST_TERMINAL_LIBRARIES = (
    "libncursesw.so.6",
    "libncurses.so.6",
    "libtinfo.so.6",
)
LINUXDEPLOY_PRIVATE_LIBRARY_ALIASES = {
    "libMIOpen.so.1": "libMIOpen.so",
    "libamd_comgr.so.3": "libamd_comgr.so",
    "libamdhip64.so.7": "libamdhip64.so",
    "libaotriton_v2.so.0.12.0": "libaotriton_v2.so",
    "libhipblas.so.3": "libhipblas.so",
    "libhipblaslt.so.1": "libhipblaslt.so",
    "libhipfft.so.0": "libhipfft.so",
    "libhiprand.so.1": "libhiprand.so",
    "libhiprtc.so.7": "libhiprtc.so",
    "libhipsolver.so.1": "libhipsolver.so",
    "libhipsparse.so.4": "libhipsparse.so",
    "libhipsparselt.so.0": "libhipsparselt.so",
    "libhsa-amd-aqlprofile64.so.1": "libhsa-amd-aqlprofile64.so",
    "libhsa-runtime64.so.1": "libhsa-runtime64.so",
    "librccl.so.1": "librccl.so",
    "librocblas.so.5": "librocblas.so",
    "librocfft.so.0": "librocfft.so",
    "librocm-core.so.1": "librocm-core.so",
    "librocm_smi64.so.1": "librocm_smi64.so",
    "librocprofiler-register.so.0": "librocprofiler-register.so",
    "librocprofiler-sdk.so.1": "librocprofiler-sdk.so",
    "librocrand.so.1": "librocrand.so",
    "librocroller.so.1": "librocroller.so",
    "librocsolver.so.0": "librocsolver.so",
    "librocsparse.so.1": "librocsparse.so",
    "libroctracer64.so.4": "libroctracer64.so",
    "libroctx64.so.4": "libroctx64.so",
}
# Every library linuxdeploy must leave to the host; verify_appimage_host_libraries.py checks the
# finished AppImage for them.
HOST_PROVIDED_LIBRARIES = (
    *LINUXDEPLOY_DRIVER_LIBRARIES,
    *LINUXDEPLOY_HOST_GRAPHICS_LIBRARIES,
    *LINUXDEPLOY_HOST_TERMINAL_LIBRARIES,
)


def external_payload_backend() -> str:
    """The backend an external engine payload declares: CI's edition, else CUDA."""
    return (os.environ.get("LOCALSR_UPDATE_BACKEND") or "cuda").upper()


def windows_host() -> bool:
    """True when this build runs on Windows. Tests patch this, never the global ``os.name``:
    with ``os.name`` changed, every ``Path()`` in the process (pytest's own included) raises."""
    return os.name == "nt"


def run(command: list[str], *, cwd: Path = ROOT, env: dict[str, str] | None = None) -> None:
    print("+", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def rust_build_environment() -> dict[str, str]:
    """Return an environment where Cargo is visible to the Tauri CLI.

    GUI terminals and automation shells do not always source rustup's shell
    setup. Resolve the selected toolchain explicitly without changing the
    user's login-shell configuration.
    """
    env = os.environ.copy()
    if shutil.which("cargo", path=env.get("PATH")):
        return env
    rustup = shutil.which("rustup", path=env.get("PATH"))
    if not rustup:
        raise SystemExit("Cargo is missing. Install the stable Rust toolchain with rustup first.")
    result = subprocess.run(
        [rustup, "which", "cargo"],
        check=True,
        capture_output=True,
        text=True,
    )
    cargo = Path(result.stdout.strip())
    if not cargo.is_file():
        raise SystemExit(f"rustup returned an unavailable Cargo executable: {cargo}")
    env["PATH"] = os.pathsep.join([str(cargo.parent), env.get("PATH", "")])
    return env


def tauri_build_environment() -> dict[str, str]:
    """Return the environment used by the native Tauri bundler.

    linuxdeploy inspects every ELF file in an AppDir, including the already
    self-contained PyInstaller worker.  NumPy and other wheels deliberately
    give their private libraries unique names and resolve them from adjacent
    ``*.libs`` directories.  Expose those directories while *building* the
    AppImage so linuxdeploy can resolve the same private dependencies instead
    of failing after the Rust application has compiled.

    This path is only used by the packager.  It is not written into the app or
    inherited by the installed worker at runtime.
    """

    env = rust_build_environment()
    if not sys.platform.startswith("linux") or not ENGINE_DIR.is_dir():
        return env

    env["NO_STRIP"] = "true"
    library_dirs = sorted(
        {str(path.parent) for path in ENGINE_DIR.rglob("*.so*") if path.is_file()}
    )
    existing = env.get("LD_LIBRARY_PATH")
    if existing:
        library_dirs.append(existing)
    if library_dirs:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(library_dirs)
    return env


def _symlink_engine_libs_for_linuxdeploy() -> list[Path]:
    """Symlink hash-named PyInstaller .so files into /usr/local/lib.

    linuxdeploy runs as an AppImage whose bundled dynamic linker ignores the
    caller's LD_LIBRARY_PATH.  When it encounters a PyInstaller-packaged
    binary that lists another hash-named PyInstaller lib (e.g.
    libavcodec-9aae324f.so.59.37.100) as a NEEDED entry, it fails with
    "Could not find dependency" because that hashed name does not exist at any
    standard system path.

    Creating temporary symlinks in /usr/local/lib lets linuxdeploy's bundled
    ldd/patchelf resolve these cross-references.  Temporary stub libraries also
    let ldd resolve host-provided NVIDIA driver sonames that must remain
    external to the AppImage.  Some wheel-packaged private libraries advertise
    versioned SONAME dependencies even though the wheel ships an unversioned
    file, so this also creates known private aliases back to the bundled engine
    libraries.  The caller is responsible for removing the returned paths after
    the build completes.
    """
    if not sys.platform.startswith("linux") or not ENGINE_DIR.is_dir():
        return []

    system_lib = LINUXDEPLOY_SYSTEM_LIB
    created: list[Path] = []

    driver_stub_dir = BUILD_ROOT / "linuxdeploy-driver-stubs"
    driver_stub_dir.mkdir(parents=True, exist_ok=True)
    driver_stub_source = driver_stub_dir / "stub.c"
    driver_stub_source.write_text("void __localsr_linuxdeploy_stub(void) {}\n", encoding="utf-8")
    for driver_library in LINUXDEPLOY_DRIVER_LIBRARIES:
        stub = driver_stub_dir / driver_library
        if not stub.exists():
            compiler = shutil.which("cc") or shutil.which("gcc")
            if compiler is None:
                raise SystemExit(
                    "cannot create linuxdeploy driver stubs because no C compiler is available"
                )
            subprocess.run(
                [
                    compiler,
                    "-shared",
                    f"-Wl,-soname,{driver_library}",
                    "-o",
                    str(stub),
                    str(driver_stub_source),
                ],
                check=True,
            )
        dest = system_lib / driver_library
        if not dest.exists() and not dest.is_symlink():
            result = subprocess.run(
                ["sudo", "ln", "-sf", str(stub.resolve()), str(dest)],
                capture_output=True,
            )
            if result.returncode == 0:
                created.append(dest)

    for so_file in sorted(ENGINE_DIR.rglob("*.so*")):
        if not so_file.is_file():
            continue
        dest = system_lib / so_file.name
        if dest.exists() or dest.is_symlink():
            continue
        try:
            dest.symlink_to(so_file.resolve())
            created.append(dest)
        except OSError:
            # We lack direct write access; try with sudo (a non-root user with
            # passwordless sudo, as on a CI runner).
            result = subprocess.run(
                ["sudo", "ln", "-sf", str(so_file.resolve()), str(dest)],
                capture_output=True,
            )
            if result.returncode == 0:
                created.append(dest)
    available_engine_libs = {
        so_file.name: so_file.resolve()
        for so_file in sorted(ENGINE_DIR.rglob("*.so*"))
        if so_file.is_file()
    }
    for alias, target_name in sorted(LINUXDEPLOY_PRIVATE_LIBRARY_ALIASES.items()):
        target = available_engine_libs.get(target_name)
        if target is None:
            continue
        dest = system_lib / alias
        if dest.exists() or dest.is_symlink():
            continue
        try:
            dest.symlink_to(target)
            created.append(dest)
        except OSError:
            result = subprocess.run(
                ["sudo", "ln", "-sf", str(target), str(dest)],
                capture_output=True,
            )
            if result.returncode == 0:
                created.append(dest)
    if created:
        # linuxdeploy resolves dependencies through ldd.  On Ubuntu runners, new
        # /usr/local/lib entries are not visible to ldd until ldconfig refreshes
        # the dynamic linker cache.
        ldconfig = subprocess.run(["sudo", "ldconfig"], capture_output=True, text=True)
        if ldconfig.returncode != 0:
            raise SystemExit(
                "created linuxdeploy library symlinks but sudo ldconfig failed: "
                + ldconfig.stderr.strip()
            )
        print(
            f"Created {len(created)} /usr/local/lib symlink(s) and refreshed"
            " ldconfig to expose PyInstaller engine libs to linuxdeploy.",
            flush=True,
        )
    return created


def _wrap_linuxdeploy_for_appimage() -> Path | None:
    """Temporarily add host graphics library excludes to linuxdeploy.

    Tauri invokes the cached linuxdeploy AppImage directly and does not expose
    linuxdeploy's ``--exclude-library`` arguments through tauri.conf.json.
    CUDA workers legitimately retain a runtime dependency on the host NVIDIA
    driver library, which is absent from the packaging VM and must not be
    bundled into the AppImage.  Replace the cached tool with a tiny compiled
    launcher only for the duration of this build, then restore the original
    binary.  Using an ELF launcher avoids Tauri/AppImage launch failures that
    occur when the cached AppImage path is replaced with a shell script.
    """
    if not sys.platform.startswith("linux"):
        return None

    linuxdeploy = Path.home() / ".cache" / "tauri" / "linuxdeploy-x86_64.AppImage"
    if not linuxdeploy.is_file():
        return None
    backup = linuxdeploy.with_name(f"{linuxdeploy.name}.localsr-original")
    if backup.exists():
        raise SystemExit(f"stale linuxdeploy backup requires manual cleanup: {backup}")

    compiler = shutil.which("cc") or shutil.which("gcc")
    if compiler is None:
        raise SystemExit("cannot wrap linuxdeploy because no C compiler is available")

    excludes = [*HOST_PROVIDED_LIBRARIES]
    exclude_arguments = "".join(
        f"  next[out++] = {json.dumps('--exclude-library=' + name)};\n" for name in excludes
    )
    wrapper_dir = BUILD_ROOT / "linuxdeploy-wrapper"
    wrapper_dir.mkdir(parents=True, exist_ok=True)
    source = wrapper_dir / "linuxdeploy-wrapper.c"
    binary = wrapper_dir / "linuxdeploy-wrapper"
    remove_libraries = "".join(
        f"  if (remove_library(appdir, {json.dumps(name)})) return 1;\n" for name in excludes
    )
    source.write_text(
        "#include <errno.h>\n"
        "#include <stdio.h>\n"
        "#include <stdlib.h>\n"
        "#include <string.h>\n"
        "#include <unistd.h>\n"
        "#include <sys/wait.h>\n"
        f"static const char *backup_path = {json.dumps(str(backup))};\n"
        "static int remove_library(const char *appdir, const char *name) {\n"
        "  size_t size = strlen(appdir) + strlen(name) + 16;\n"
        "  char *path = malloc(size); if (!path) return 1;\n"
        '  snprintf(path, size, "%s/usr/lib/%s", appdir, name);\n'
        "  int result = unlink(path); int error = errno; free(path);\n"
        "  if (result && error != ENOENT) { errno = error; perror(name); return 1; }\n"
        "  return 0;\n"
        "}\n"
        "int main(int argc, char **argv) {\n"
        '  FILE *log = fopen(getenv("LOCALSR_LINUXDEPLOY_WRAPPER_LOG") ? getenv("LOCALSR_LINUXDEPLOY_WRAPPER_LOG") : "/tmp/localsr-linuxdeploy-wrapper.log", "a");\n'
        "  if (log) {\n"
        '    fputs("wrapper argv:", log);\n'
        '    for (int i = 1; i < argc; ++i) fprintf(log, " <%s>", argv[i] ? argv[i] : "");\n'
        "    fputc('\\n', log);\n"
        "    fclose(log);\n"
        "  }\n"
        "  int first = 1;\n"
        "  while (first < argc && argv[first] && argv[first][0] == '\\0') first++;\n"
        f"  char **next = calloc((size_t)argc + {len(excludes) + 3}, sizeof(char *));\n"
        "  if (!next) return 127;\n"
        "  int out = 0;\n"
        "  next[out++] = (char *)backup_path;\n"
        '  if (first < argc && strcmp(argv[first], "--appimage-extract-and-run") == 0) next[out++] = argv[first++];\n'
        + exclude_arguments
        + "  const char *appdir = NULL; int appimage = 0;\n"
        "  for (int i = first; i < argc; ++i) {\n"
        '    if (!strcmp(argv[i], "--appdir") && i + 1 < argc) appdir = argv[i + 1];\n'
        '    if (!strncmp(argv[i], "--appdir=", 9)) appdir = argv[i] + 9;\n'
        '    if (!strcmp(argv[i], "--output=appimage") || (!strcmp(argv[i], "--output") && i + 1 < argc && !strcmp(argv[i + 1], "appimage"))) appimage = 1;\n'
        "  }\n"
        "  int prefix = out;\n"
        "  for (int i = first; i < argc; ++i) {\n"
        '    if (appimage && appdir && !strcmp(argv[i], "--output=appimage")) continue;\n'
        '    if (appimage && appdir && !strcmp(argv[i], "--output") && i + 1 < argc && !strcmp(argv[i + 1], "appimage")) { i++; continue; }\n'
        "    next[out++] = argv[i];\n"
        "  }\n"
        "  next[out] = NULL;\n"
        # Media plugins can copy excluded libraries back into the AppDir.
        # Deploy plugins first, remove only host libraries, then generate the
        # AppImage in a second pass that has no deployment plugins.
        "  if (appimage && appdir) {\n"
        "    pid_t child = fork(); if (child < 0) return 127;\n"
        "    if (!child) { execv(backup_path, next); _exit(127); }\n"
        "    int status; while (waitpid(child, &status, 0) < 0) { if (errno != EINTR) return 127; }\n"
        "    if (!WIFEXITED(status) || WEXITSTATUS(status)) return WIFEXITED(status) ? WEXITSTATUS(status) : 1;\n"
        + remove_libraries
        + "    out = prefix;\n"
        '    next[out++] = "--appdir"; next[out++] = (char *)appdir;\n'
        '    next[out++] = "--output"; next[out++] = "appimage"; next[out] = NULL;\n'
        "  }\n"
        "  execv(backup_path, next);\n"
        '  log = fopen(getenv("LOCALSR_LINUXDEPLOY_WRAPPER_LOG") ? getenv("LOCALSR_LINUXDEPLOY_WRAPPER_LOG") : "/tmp/localsr-linuxdeploy-wrapper.log", "a");\n'
        '  if (log) { fprintf(log, "execv failed: %s\\n", strerror(errno)); fclose(log); }\n'
        '  fprintf(stderr, "localsr linuxdeploy wrapper execv failed: %s\\n", strerror(errno));\n'
        "  return 127;\n"
        "}\n",
        encoding="utf-8",
    )
    subprocess.run([compiler, "-O2", "-o", str(binary), str(source)], check=True)

    linuxdeploy.rename(backup)
    shutil.copy2(binary, linuxdeploy)
    linuxdeploy.chmod(0o755)
    print(
        "Wrapped linuxdeploy with an ELF launcher to exclude host graphics libraries: "
        + ", ".join(excludes),
        flush=True,
    )
    return backup


def _restore_linuxdeploy_wrapper(backup: Path | None) -> None:
    if backup is None:
        return
    linuxdeploy = backup.with_name(backup.name.removesuffix(".localsr-original"))
    try:
        linuxdeploy.unlink(missing_ok=True)
        backup.rename(linuxdeploy)
    except OSError as error:
        raise RuntimeError(f"could not restore linuxdeploy wrapper: {error}") from error


def _find_appimage_squashfs_offset(artifact: Path) -> int:
    result = subprocess.run(
        [str(artifact), "--appimage-offset"],
        capture_output=True,
        text=True,
        timeout=15,
    )
    if result.returncode == 0 and result.stdout.strip().isdigit():
        return int(result.stdout.strip())

    with artifact.open("rb") as stream:
        header = stream.read(64 * 1024 * 1024)
    offset = header.find(b"hsqs")
    if offset != -1:
        return offset
    raise RuntimeError(f"could not locate SquashFS payload offset in {artifact}")


def _copy_bytes(source: Path, destination: Path, *, limit: int | None = None) -> None:
    remaining = limit
    with source.open("rb") as src, destination.open("ab") as dst:
        while remaining is None or remaining > 0:
            chunk_size = 1024 * 1024 if remaining is None else min(1024 * 1024, remaining)
            chunk = src.read(chunk_size)
            if not chunk:
                break
            dst.write(chunk)
            if remaining is not None:
                remaining -= len(chunk)


def prune_patent_encumbered_media(appdir: Path) -> list[Path]:
    """Remove GStreamer plugins and host codec libraries outside the codec policy.

    Applies to both Linux AppDirs (``usr/lib/gstreamer-1.0``) and unpacked
    ``.deb`` package trees (``usr/lib/<productName>/gstreamer-1.0``) so both
    formats enforce the same ``LINUX_GSTREAMER_PLUGIN_ALLOWLIST``. The frozen
    worker's own LGPL media runtime lives elsewhere and is validated separately
    by ``verify_codec_allowlist.py``.
    """
    removed: list[Path] = []
    pruned_needs: set[str] = set()
    for plugin_dir in sorted(appdir.rglob("gstreamer-1.0")):
        if not plugin_dir.is_dir():
            continue
        for plugin in sorted(plugin_dir.glob("libgst*.so*")):
            name = plugin.name.removeprefix("libgst").split(".so", 1)[0]
            if name not in LINUX_GSTREAMER_PLUGIN_ALLOWLIST:
                pruned_needs |= _safe_elf_needed(plugin)
                plugin.unlink()
                removed.append(plugin)
    for library_dir in (appdir / "usr" / "lib", appdir / "usr" / "lib" / "x86_64-linux-gnu"):
        if not library_dir.is_dir():
            continue
        for library in sorted(library_dir.iterdir()):
            if (library.is_file() or library.is_symlink()) and library.name.startswith(
                LINUX_FORBIDDEN_HOST_MEDIA_LIBRARIES
            ):
                library.unlink()
                removed.append(library)
    removed.extend(remove_orphaned_plugin_libraries(appdir, pruned_needs))
    return removed


def _drop_pixbuf_cache_entries(text: str, names: set[str]) -> str:
    """``loaders.cache`` without the blocks of the named loader modules."""
    blocks = text.split("\n\n")
    kept = []
    for block in blocks:
        first = next(
            (line for line in block.splitlines() if line.strip() and not line.startswith("#")),
            "",
        )
        module = first.strip().strip('"')
        if module and Path(module).name in names:
            continue
        kept.append(block)
    return "\n\n".join(kept)


def prune_unused_pixbuf_loaders(appdir: Path) -> list[Path]:
    """Remove the gdk-pixbuf loaders the app does not need, and the libraries only they used.

    linuxdeploy's GTK plugin copies every host loader into the AppDir (flattened into usr/lib
    and under the loader directory) and lists them in ``loaders.cache``. The dropped loaders
    leave the cache too, so gdk-pixbuf never tries to open a missing module.
    """
    names = set(LINUX_DROPPED_PIXBUF_LOADERS)
    loaders = sorted(
        path
        for path in appdir.rglob("libpixbufloader-*.so")
        if path.name in names and (path.is_file() or path.is_symlink())
    )
    needs: set[str] = set()
    for loader in loaders:
        if loader.exists():
            needs |= _safe_elf_needed(loader)
    for loader in loaders:
        loader.unlink(missing_ok=True)
    for cache in sorted(appdir.rglob("loaders.cache")):
        if not cache.is_file() or cache.is_symlink():
            continue
        text = cache.read_text(encoding="utf-8", errors="surrogateescape")
        pruned = _drop_pixbuf_cache_entries(text, names)
        if pruned != text:
            cache.write_text(pruned, encoding="utf-8", errors="surrogateescape")
    return loaders + remove_orphaned_plugin_libraries(appdir, needs)


def _in_appdir_engine(rel: Path) -> bool:
    parts = rel.parts
    return len(parts) > 3 and parts[:2] == ("usr", "lib") and parts[3] == "engine"


def _symlink_depends_on(candidate: Path, target: Path) -> bool:
    """True when following symlink ``candidate`` traverses ``target``."""
    try:
        target_id = target.parent.resolve() / target.name
    except OSError:
        return False
    current = candidate
    seen: set[Path] = set()
    while current.is_symlink():
        try:
            current_id = current.parent.resolve() / current.name
        except OSError:
            return False
        if current_id in seen:
            return False
        seen.add(current_id)
        try:
            raw = os.readlink(current)
        except OSError:
            return False
        nxt = Path(raw if os.name == "nt" else raw.replace("\\", "/"))
        if not nxt.is_absolute():
            nxt = current.parent / nxt
        if nxt.name in {"", ".", ".."}:
            return False
        try:
            next_id = nxt.parent.resolve() / nxt.name
        except OSError:
            return False
        if next_id == target_id:
            return True
        current = nxt
    return False


def prune_appdir_dev_artifacts(appdir: Path) -> list[Path]:
    """Remove static/libtool archives and redundant -dev linker .so files under usr/lib.

    linuxdeploy's GTK plugin copies host loader directories (pulling libwmf-dev's io-wmf.a)
    and pkg-config library globs (pulling unversioned lib*.so linker files from *-dev
    packages alongside their versioned runtime .so.<N> files). Static archives have no
    runtime role and are skipped by build_source_bundle.py's shared-library notice/source
    scanner. Unversioned .so files under usr/lib outside the worker engine go only when
    their versioned runtime sibling is already present and either dpkg assigns them to a
    *-dev package or they are unowned symlinks/SONAME duplicates of that sibling, preserving
    runtime plugins and unversioned-SONAME libraries such as libdb-5.3.so.
    """
    usr_lib = appdir / "usr" / "lib"
    if not usr_lib.is_dir():
        return []
    app_root = appdir.resolve()
    removed: list[Path] = []
    so_candidates: list[Path] = []
    usr_lib_paths = sorted(usr_lib.rglob("*"))
    usr_lib_symlinks = [entry for entry in usr_lib_paths if entry.is_symlink()]
    for path in usr_lib_paths:
        rel = path.relative_to(appdir)
        if _in_appdir_engine(rel):
            continue
        if not (path.is_file() or path.is_symlink()):
            continue
        if path.suffix.lower() in {".a", ".la"}:
            path.unlink()
            removed.append(path)
            continue
        if not path.name.endswith(".so"):
            continue
        if path.is_symlink():
            try:
                resolved = path.resolve()
            except OSError:
                continue
            if not resolved.is_file() or not resolved.is_relative_to(app_root):
                continue
        if any(_symlink_depends_on(link, path) for link in usr_lib_symlinks if link != path):
            continue
        prefix = f"{path.name}."
        has_versioned_sibling = any(
            (sib.is_file() or sib.is_symlink())
            and sib.exists()
            and sib.name.startswith(prefix)
            and sib.name[len(prefix) : len(prefix) + 1].isdigit()
            and not _symlink_depends_on(sib, path)
            for sib in path.parent.iterdir()
        )
        if has_versioned_sibling:
            so_candidates.append(path)

    if not so_candidates:
        return removed

    candidate_host_paths: dict[Path, list[str]] = {}
    ordered_queries: list[str] = []
    seen_queries: set[str] = set()
    for path in so_candidates:
        rel_posix = path.relative_to(appdir).as_posix()
        host_paths = [f"/{rel_posix}"]
        if rel_posix.startswith("usr/lib/") and not rel_posix.startswith(
            "usr/lib/x86_64-linux-gnu/"
        ):
            host_paths.append(f"/usr/lib/x86_64-linux-gnu/{rel_posix[len('usr/lib/') :]}")
        host_paths.extend(
            [f"/usr/lib/x86_64-linux-gnu/{path.name}", f"/lib/x86_64-linux-gnu/{path.name}"]
        )
        candidate_host_paths[path] = host_paths
        for hp in host_paths:
            if hp not in seen_queries:
                seen_queries.add(hp)
                ordered_queries.append(hp)

    host_owners: dict[str, str] = {}
    if ordered_queries and shutil.which("dpkg") is not None:
        proc = subprocess.run(
            ["dpkg", "-S", *ordered_queries],
            capture_output=True,
            text=True,
            check=False,
        )
        for line in proc.stdout.splitlines():
            if line.startswith("diversion by ") or ": " not in line:
                continue
            owner_part, found_path = line.split(": ", 1)
            pkg = owner_part.split(",", 1)[0].split(":", 1)[0].strip()
            if pkg:
                host_owners.setdefault(found_path.strip(), pkg)

    for path in so_candidates:
        owner = next(
            (host_owners[hp] for hp in candidate_host_paths[path] if hp in host_owners),
            None,
        )
        should_remove = False
        if owner is not None:
            should_remove = owner.lower().endswith("-dev")
        elif path.is_symlink():
            resolved = path.resolve()
            if _is_elf(resolved):
                soname, _ = _elf_dynamic(resolved)
                if soname == path.name:
                    should_remove = False
                elif soname:
                    should_remove = (path.parent / soname).exists()
                else:
                    should_remove = True
            else:
                should_remove = True
        elif _is_elf(path):
            soname, _ = _elf_dynamic(path)
            should_remove = bool(soname and soname != path.name and (path.parent / soname).exists())
        if should_remove:
            path.unlink()
            removed.append(path)
    return removed


def verify_no_forbidden_appdir_libraries(appdir: Path) -> None:
    """Fail when a GPL-only host library is still in the AppDir after pruning."""
    found = sorted(
        path.relative_to(appdir).as_posix()
        for path in appdir.rglob("lib*.so*")
        if LINUX_FORBIDDEN_APPDIR_LIBRARY.match(path.name)
    )
    if found:
        raise SystemExit(
            "The AppImage would ship GPL-only host libraries (find what still needs them): "
            + ", ".join(found)
        )


def stage_host_package_notices(appdir: Path) -> list[str]:
    """Put each bundled Ubuntu package's copyright file and the licences they cite in the AppDir.

    The package list is the one the corresponding-source bundle uses
    (``build_source_bundle.host_library_packages``), so every package whose source ships also
    has its notice inside the AppImage; build_source_bundle.py --apt-sources checks it. The
    pinned WebKitGTK, which no package owns, brings its licence files from
    ``WEBKITGTK_NOTICE_DIR`` (build_webkitgtk.sh check-appdir checks them).
    """
    if WEBKITGTK_NOTICE_DIR.is_dir():
        shutil.copytree(
            WEBKITGTK_NOTICE_DIR,
            appdir / "usr" / "share" / "doc" / WEBKITGTK_NOTICE_DIR.name,
            dirs_exist_ok=True,
        )
    if shutil.which("dpkg") is None:
        print(
            "warning: no dpkg on this build host, so the AppImage gets no Ubuntu package "
            "notices; build_source_bundle.py --apt-sources refuses such an AppImage.",
            flush=True,
        )
        return []
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import build_source_bundle
    finally:
        sys.path.pop(0)
    return build_source_bundle.stage_host_package_notices(appdir)


def _safe_elf_needed(path: Path) -> set[str]:
    """NEEDED entries of an ELF file; empty for non-ELF files or without readelf."""
    try:
        if not _is_elf(path):
            return set()
        return _elf_dynamic(path)[1]
    except OSError:
        return set()


def remove_orphaned_plugin_libraries(appdir: Path, pruned_needs: set[str]) -> list[Path]:
    """Remove shared libraries that only pruned GStreamer plugins needed.

    linuxdeploy's GStreamer plugin deploys every host plugin with its dependencies
    (libgstaasink.so -> libaa -> libgpm.so.2, GPL). Deleting the plugin leaves those
    libraries behind in usr/lib. A library goes when the pruned plugins needed it,
    directly or through another bundled library, and nothing that remains needs it.
    The engine directory and the remaining plugins always count as remaining files.
    """
    if not pruned_needs:
        return []
    # One entry per real library file, with every name it answers to (symlinks, SONAME).
    libraries: dict[Path, tuple[set[str], set[str]]] = {}
    links: dict[Path, list[Path]] = {}
    roots_needed: set[str] = set()
    root_paths: list[Path] = []
    app_root = appdir.resolve()
    for path in sorted(appdir.rglob("*")):
        if path.is_symlink():
            target = path.resolve()
            if target.is_file() and app_root in target.parents:
                links.setdefault(target, []).append(path)
            continue
        if not path.is_file() or not _is_elf(path):
            continue
        relative_parents = {parent.name for parent in path.relative_to(appdir).parents}
        if (
            ".so" in path.name
            and path.parent.name != "gstreamer-1.0"
            and "engine" not in relative_parents
        ):
            soname, needed = None, set()
            try:
                soname, needed = _elf_dynamic(path)
            except OSError:
                pass
            libraries[path.resolve()] = ({path.name} | ({soname} if soname else set()), needed)
        else:
            root_paths.append(path)
    for target, aliases in links.items():
        if target in libraries:
            libraries[target][0].update(alias.name for alias in aliases)
    for path in root_paths:
        roots_needed |= _safe_elf_needed(path)

    def closure(seed: set[str], allowed: set[Path]) -> set[Path]:
        reached: set[Path] = set()
        needed = set(seed)
        while True:
            more = {path for path in allowed if path not in reached and libraries[path][0] & needed}
            if not more:
                return reached
            reached |= more
            for path in more:
                needed |= libraries[path][1]

    candidates = closure(pruned_needs, set(libraries))
    keep_seed = set(roots_needed)
    for path in set(libraries) - candidates:
        keep_seed |= libraries[path][1]
    kept = closure(keep_seed, candidates)
    removed: list[Path] = []
    for path in sorted(candidates - kept):
        for alias in links.get(path, []):
            alias.unlink()
            removed.append(alias)
        path.unlink()
        removed.append(path)
        print(f"Removed orphaned library of pruned plugins: {path}", flush=True)
    return removed


# What WebKitGTK needs to play the VP9/WebM playback copies (issue #185). 0.6.0 shipped
# GStreamer's core without any plugins; on a system whose plugins are elsewhere (Arch,
# Fedora) or built for a newer GStreamer, video previews froze the app. GStreamer 1.20
# has videoconvert and videoscale; newer ones merge them into videoconvertscale.
LINUX_GSTREAMER_REQUIRED_PLUGINS = (
    "coreelements",
    "typefindfunctions",
    "playback",
    "app",
    "matroska",
    "vpx",
    "autodetect",
    "audioconvert",
    "audioresample",
    "volume",
)


def remove_unused_gstreamer_helpers(appdir: Path) -> list[Path]:
    """Remove unused GStreamer helper executables (such as the PTP network-clock helper)."""
    removed: list[Path] = []
    for helper in sorted(appdir.rglob("gst-ptp-helper")):
        if helper.is_file() or helper.is_symlink():
            helper.unlink()
            removed.append(helper)
    return removed


def verify_linux_gstreamer_bundle(appdir: Path) -> None:
    """Fail unless the AppDir plays video with its own GStreamer plugins only."""
    plugin_dir = appdir / "usr" / "lib" / "gstreamer-1.0"
    present = {
        plugin.name.removeprefix("libgst").split(".so", 1)[0]
        for plugin in plugin_dir.glob("libgst*.so*")
    }
    missing = [name for name in LINUX_GSTREAMER_REQUIRED_PLUGINS if name not in present]
    if not present & {"videoconvertscale", "videoconvert"}:
        missing.append("videoconvert")
    problems = []
    if missing:
        problems.append(f"GStreamer plugins missing from {plugin_dir}: {', '.join(missing)}")
    if not any(path.is_file() for path in appdir.rglob("gst-plugin-scanner")):
        problems.append("gst-plugin-scanner is missing")
    if any(path.is_file() or path.is_symlink() for path in appdir.rglob("gst-ptp-helper")):
        problems.append("gst-ptp-helper must be excluded from the AppDir")
    hooks = sorted((appdir / "apprun-hooks").glob("*gstreamer*"))
    apprun = appdir / "AppRun"
    apprun_text = apprun.read_text(errors="replace") if apprun.is_file() else ""
    if not hooks or not any(hook.name in apprun_text for hook in hooks):
        problems.append("AppRun does not load a GStreamer hook that points at the bundled plugins")
    if problems:
        raise SystemExit("The AppImage cannot play video previews:\n- " + "\n- ".join(problems))


def remove_host_provided_libraries(appdir: Path) -> list[Path]:
    """Remove driver and host-graphics libraries that linuxdeploy must never bundle.

    The linuxdeploy wrapper excludes them, but only when Tauri's linuxdeploy is
    already cached; on a fresh runner Tauri downloads it mid-build and they slip in.
    That includes the stub libcuda.so.1 this script compiles for dependency
    resolution, which would shadow the user's NVIDIA driver, and Wayland libraries
    that make WebKit abort on newer desktops.
    """
    names = set(HOST_PROVIDED_LIBRARIES)
    removed: list[Path] = []
    for library_dir in (appdir / "usr" / "lib", appdir / "usr" / "lib" / "x86_64-linux-gnu"):
        if not library_dir.is_dir():
            continue
        for library in sorted(library_dir.iterdir()):
            if library.name in names and (library.is_file() or library.is_symlink()):
                library.unlink()
                removed.append(library)
    return removed


def _elf_dynamic(path: Path) -> tuple[str | None, set[str]]:
    """The SONAME and the NEEDED entries of an ELF file."""
    dynamic = subprocess.run(
        ["readelf", "-d", "-W", str(path)], capture_output=True, text=True, check=False
    ).stdout
    soname = re.search(r"Library soname: \[([^\]]+)\]", dynamic)
    return (soname.group(1) if soname else None), set(
        re.findall(r"Shared library: \[([^\]]+)\]", dynamic)
    )


def _is_elf(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        return stream.read(4) == b"\x7fELF"


def remove_engine_library_copies(appdir: Path) -> list[Path]:
    """Remove the copies of the engine's own libraries that linuxdeploy puts in usr/lib.

    linuxdeploy also deploys the dependencies of the worker's libraries into usr/lib, and
    the AppImage's AppRun puts usr/lib first on LD_LIBRARY_PATH, so the worker loads those
    copies instead of its own files. They break where a library opens a neighbour by
    name: rocSHMEM's constructor opens libnuma.so, which exists only next to torch, and
    calls exit() without it, and rocprofiler-sdk's exit handler then deadlocks the load
    of torch. The engine is self-contained, so a copy goes unless something outside the
    engine needs it.
    """
    library_root = appdir / "usr" / "lib"
    engines = sorted(path for path in library_root.glob("*/engine") if path.is_dir())
    if len(engines) != 1:
        raise RuntimeError(f"expected one engine directory in {library_root}, found {engines}")
    engine = engines[0]
    engine_names: set[str] = set()
    for library in engine.rglob("*.so*"):
        if _is_elf(library):
            engine_names.add(library.name)
            soname, _ = _elf_dynamic(library)
            if soname:
                engine_names.add(soname)

    copies: dict[Path, tuple[set[str], set[str]]] = {}
    for library in sorted(library_root.iterdir()):
        if not _is_elf(library.resolve()):
            continue
        soname, needed = _elf_dynamic(library.resolve())
        names = {library.name} | ({soname} if soname else set())
        if names & engine_names:
            copies[library] = (names, needed)

    # Everything outside the engine stays, and so does every copy it needs, directly or
    # through another copy.
    needed: set[str] = set()
    for path in appdir.rglob("*"):
        if path in copies or engine in path.parents or not _is_elf(path):
            continue
        needed |= _elf_dynamic(path)[1]
    kept: set[Path] = set()
    while True:
        more = {path for path, (names, _) in copies.items() if path not in kept and names & needed}
        if not more:
            break
        kept |= more
        for path in more:
            needed |= copies[path][1]

    removed = [path for path in copies if path not in kept]
    for path in removed:
        path.unlink()
    return removed


def appimage_product_name(root: Path | None = None) -> str:
    """Return the Tauri productName used under AppDir/usr/lib/<productName>."""
    base = ROOT if root is None else root
    tauri_conf = base / "desktop" / "src-tauri" / "tauri.conf.json"
    if tauri_conf.is_file():
        name = json.loads(tauri_conf.read_text(encoding="utf-8")).get("productName")
        if isinstance(name, str) and name.strip():
            return name.strip()
    return APPIMAGE_NAME


def _requested_bundle_formats(bundles: str | None) -> list[str]:
    if not bundles:
        return []
    return [part.strip().lower() for part in bundles.split(",") if part.strip()]


def _is_linux_appimage_only_bundle(bundles: str | None) -> bool:
    return sys.platform.startswith("linux") and _requested_bundle_formats(bundles) == ["appimage"]


def _includes_linux_appimage_bundle(bundles: str | None, *, no_bundle: bool = False) -> bool:
    if not sys.platform.startswith("linux") or no_bundle:
        return False
    requested = _requested_bundle_formats(bundles)
    return not requested or "all" in requested or "appimage" in requested


def _includes_linux_deb_bundle(bundles: str | None, *, no_bundle: bool = False) -> bool:
    if not sys.platform.startswith("linux") or no_bundle:
        return False
    requested = _requested_bundle_formats(bundles)
    return not requested or "all" in requested or "deb" in requested


def stage_engine_into_appdir(
    appdir: Path,
    engine_dir: Path,
    *,
    product_name: str | None = None,
) -> Path:
    """Copy the frozen worker engine into an AppDir after linuxdeploy finishes.

    linuxdeploy walks every ELF under usr/lib and rewrites RPATH with patchelf,
    which overwrites wheel RPATHs (even injecting build-host paths) and mutates
    Intel XPU runtime libraries so their SHA-256 no longer matches wheel RECORD
    hashes. Staging the self-contained PyInstaller engine after linuxdeploy keeps
    every engine binary byte-identical to its PyInstaller output.
    """
    source = engine_dir.resolve()
    if not source.is_dir():
        raise RuntimeError(f"missing worker engine directory: {engine_dir}")
    resolved_product = appimage_product_name() if product_name is None else product_name
    destination = appdir / "usr" / "lib" / resolved_product / "engine"
    if destination.exists() or destination.is_symlink():
        if destination.resolve() == source:
            raise RuntimeError(f"refusing to overwrite source engine directory: {source}")
        if destination.is_symlink() or destination.is_file():
            destination.unlink()
        else:
            shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination)
    return destination


def verify_staged_xpu_runtime(appdir: Path) -> dict[str, object] | None:
    """Verify bundled Intel XPU runtime RECORD hashes in an AppDir before packing."""
    library_root = appdir / "usr" / "lib"
    manifests = sorted(library_root.glob("*/engine/_internal/localsr/xpu-runtime.json"))
    if not manifests:
        return None
    if len(manifests) != 1:
        raise RuntimeError(
            f"expected one XPU runtime manifest in {library_root}, found {manifests}"
        )
    manifest_path = manifests[0]
    internal_root = manifest_path.parent.parent
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"Bundled XPU runtime manifest is invalid: {manifest_path}") from exc
    torch_version = manifest.get("torch_version")
    if not isinstance(torch_version, str) or not torch_version:
        raise RuntimeError("Bundled XPU runtime manifest is missing torch_version")
    if not isinstance(manifest.get("file_hashes"), dict) or not manifest["file_hashes"]:
        raise RuntimeError("Bundled XPU runtime manifest is missing file_hashes")
    try:
        from localsr.core.xpu_runtime import verify_bundled_runtime
    except ImportError:
        src_root = str(Path(__file__).resolve().parents[1] / "src")
        if src_root not in sys.path:
            sys.path.insert(0, src_root)
        from localsr.core.xpu_runtime import verify_bundled_runtime
    return verify_bundled_runtime(internal_root, torch_version)


def appimage_build_version(root: Path | None = None) -> str:
    """Return the build version for AppImage desktop metadata."""
    base = ROOT if root is None else root
    tauri_conf = base / "desktop" / "src-tauri" / "tauri.conf.json"
    if tauri_conf.is_file():
        version = json.loads(tauri_conf.read_text(encoding="utf-8")).get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    pyproject = base / "pyproject.toml"
    if pyproject.is_file():
        with pyproject.open("rb") as stream:
            version = tomllib.load(stream).get("project", {}).get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    raise SystemExit("could not determine LocalSR build version for AppImage metadata")


def appimage_arch(target: str | None = None) -> str:
    """Return the AppImage architecture label for the target triple or host."""
    raw = target.split("-", 1)[0] if target else platform.machine()
    normalized = raw.strip().lower()
    if normalized in ("x86_64", "amd64"):
        return "x86_64"
    if normalized in ("aarch64", "arm64"):
        return "aarch64"
    return normalized


def appimage_desktop_metadata(*, version: str, arch: str) -> dict[str, str]:
    """Return the X-AppImage-* metadata entries for all Linux AppImages."""
    return {
        "X-AppImage-Homepage": APPIMAGE_HOMEPAGE,
        "X-AppImage-Name": APPIMAGE_NAME,
        "X-AppImage-Version": version,
        "X-AppImage-Arch": arch,
        "X-AppImage-UpdateURL": APPIMAGE_UPDATE_URL,
    }


def update_desktop_entry(text: str, metadata: dict[str, str]) -> str:
    """Set X-AppImage-* keys inside the [Desktop Entry] section of a .desktop file."""
    lines = text.splitlines()
    try:
        header_index = next(i for i, line in enumerate(lines) if line.strip() == "[Desktop Entry]")
    except StopIteration as error:
        raise RuntimeError(".desktop entry has no [Desktop Entry] section") from error

    section_end = len(lines)
    for index in range(header_index + 1, len(lines)):
        stripped = lines[index].strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            section_end = index
            break

    seen: set[str] = set()
    updated_section: list[str] = []
    for line in lines[header_index + 1 : section_end]:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in line:
            key = line.split("=", 1)[0].strip()
            if key in metadata:
                if key not in seen:
                    updated_section.append(f"{key}={metadata[key]}")
                    seen.add(key)
                continue
        updated_section.append(line)

    insert_at = len(updated_section)
    while insert_at > 0 and not updated_section[insert_at - 1].strip():
        insert_at -= 1
    missing_lines = [f"{key}={value}" for key, value in metadata.items() if key not in seen]
    updated_section[insert_at:insert_at] = missing_lines

    result = [*lines[: header_index + 1], *updated_section, *lines[section_end:]]
    return "\n".join(result) + "\n"


def inject_appimage_desktop_metadata(appdir: Path, *, version: str, arch: str) -> list[Path]:
    """Inject X-AppImage-* keys into all .desktop entries bundled in an AppDir."""
    appdir_root = appdir.resolve()
    candidates = [
        *sorted(appdir.glob("*.desktop")),
        *sorted((appdir / "usr" / "share" / "applications").glob("*.desktop")),
    ]
    targets: list[Path] = []
    seen_targets: set[Path] = set()
    for candidate in candidates:
        resolved = candidate.resolve()
        if not resolved.is_file() or not resolved.is_relative_to(appdir_root):
            continue
        if resolved not in seen_targets:
            seen_targets.add(resolved)
            targets.append(resolved)

    metadata = appimage_desktop_metadata(version=version, arch=arch)
    for target in targets:
        target.write_text(
            update_desktop_entry(target.read_text(encoding="utf-8"), metadata),
            encoding="utf-8",
        )
    return targets


def appimage_update_information(
    backend: str | None = None,
    kind: str | None = None,
) -> str | None:
    """Return gh-releases-zsync update info for the single-file CPU AppImage only."""
    resolved_backend = os.environ.get("LOCALSR_UPDATE_BACKEND", "") if backend is None else backend
    resolved_kind = os.environ.get("LOCALSR_UPDATE_KIND", "native") if kind is None else kind
    if resolved_backend.strip().lower() == "cpu" and resolved_kind.strip().lower() in (
        "",
        "native",
    ):
        return CPU_APPIMAGE_UPDATE_INFO
    return None


def _elf_section_table_info(
    header: bytes | bytearray,
) -> tuple[str, int, int, int, int, str]:
    """Parse ELF32/ELF64 section header table geometry from a 64-byte ELF header."""
    if len(header) < 64 or header[:4] != b"\x7fELF":
        raise RuntimeError("AppImage runtime is not a valid ELF binary")
    ei_class = header[4]
    ei_data = header[5]
    endian = "<" if ei_data == 1 else ">" if ei_data == 2 else None
    if endian is None or ei_class not in (1, 2):
        raise RuntimeError("AppImage runtime has unsupported ELF class or endianness")

    if ei_class == 2:
        e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
            endian + "QIHHHHHH", header, 40
        )
        shdr_fmt = endian + "IIQQQQIIQQ"
        min_shdr_size = 64
    else:
        e_shoff, _, _, _, _, e_shentsize, e_shnum, e_shstrndx = struct.unpack_from(
            endian + "IIHHHHHH", header, 32
        )
        shdr_fmt = endian + "IIIIIIIIII"
        min_shdr_size = 40

    if e_shoff == 0 or e_shentsize < min_shdr_size or e_shnum == 0 or e_shstrndx >= e_shnum:
        raise RuntimeError("AppImage runtime has an invalid ELF section header table")
    return shdr_fmt, e_shoff, e_shentsize, e_shnum, e_shstrndx, endian


def _elf_section_span(data: bytes | bytearray, section_name: str) -> tuple[int, int] | None:
    """Locate a non-NOBITS ELF section's (sh_offset, sh_size) inside an ELF image."""
    shdr_fmt, e_shoff, e_shentsize, e_shnum, e_shstrndx, _ = _elf_section_table_info(data[:64])
    if e_shoff + e_shentsize * e_shnum > len(data):
        raise RuntimeError("AppImage runtime has an invalid ELF section header table")

    strtab_hdr = struct.unpack_from(shdr_fmt, data, e_shoff + e_shstrndx * e_shentsize)
    strtab_off, strtab_size = strtab_hdr[4], strtab_hdr[5]
    if strtab_off + strtab_size > len(data):
        raise RuntimeError("AppImage runtime has a truncated ELF section string table")
    strtab = bytes(data[strtab_off : strtab_off + strtab_size])
    wanted = section_name.encode("utf-8")

    for index in range(e_shnum):
        hdr = struct.unpack_from(shdr_fmt, data, e_shoff + index * e_shentsize)
        sh_name, sh_type, sh_offset, sh_size = hdr[0], hdr[1], hdr[4], hdr[5]
        if sh_type == 8 or sh_name >= len(strtab):
            continue
        end = strtab.find(b"\x00", sh_name)
        name = strtab[sh_name:] if end == -1 else strtab[sh_name:end]
        if name == wanted:
            if sh_offset + sh_size > len(data):
                raise RuntimeError(f"ELF section {section_name} extends past runtime boundary")
            return sh_offset, sh_size
    return None


def _write_elf_upd_info(runtime: bytearray, update_info: str) -> None:
    span = _elf_section_span(runtime, ".upd_info")
    if span is None:
        raise RuntimeError("AppImage runtime has no .upd_info ELF section")
    offset, size = span
    encoded = update_info.encode("utf-8")
    if len(encoded) + 1 > size:
        raise RuntimeError(
            f"AppImage update information ({len(encoded)} bytes) exceeds .upd_info ({size} bytes)"
        )
    runtime[offset : offset + size] = encoded + b"\x00" * (size - len(encoded))


def read_appimage_update_information(image: Path) -> str:
    """Read the NUL-terminated .upd_info ELF section from an AppImage binary."""
    with image.open("rb") as stream:
        header = stream.read(64)
        _, e_shoff, e_shentsize, e_shnum, _, _ = _elf_section_table_info(header)
        stream.seek(0)
        runtime = stream.read(e_shoff + e_shentsize * e_shnum)
    span = _elf_section_span(runtime, ".upd_info")
    if span is None:
        return ""
    offset, size = span
    raw = runtime[offset : offset + size]
    return raw.split(b"\x00", 1)[0].decode("utf-8")


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_pinned_appimage_runtime(
    arch: str,
    *,
    cache_dir: Path | None = None,
    pin_path: Path | None = None,
) -> Path:
    """Return a SHA-256-verified copy of the pinned AppImage type2-runtime binary."""
    resolved_pin = APPIMAGE_RUNTIME_PIN if pin_path is None else pin_path
    pin = json.loads(resolved_pin.read_text(encoding="utf-8"))
    binaries = pin.get("binaries") or {}
    entry = binaries.get(arch)
    if not isinstance(entry, dict):
        raise SystemExit(f"no pinned AppImage runtime for architecture {arch!r} in {resolved_pin}")
    expected_sha = str(entry["sha256"]).lower()
    release_tag = str(pin["release_tag"])
    override = os.environ.get("LOCALSR_APPIMAGE_RUNTIME_PATH", "").strip()
    if override:
        local = Path(override)
        if not local.is_file():
            raise SystemExit(f"LOCALSR_APPIMAGE_RUNTIME_PATH does not exist: {local}")
        actual_sha = _sha256_file(local)
        if actual_sha != expected_sha:
            raise SystemExit(
                f"LOCALSR_APPIMAGE_RUNTIME_PATH SHA-256 mismatch: {actual_sha} != {expected_sha}"
            )
        return local

    dest_dir = (ROOT / ".cache" / "appimage-runtime") if cache_dir is None else cache_dir
    dest_dir.mkdir(parents=True, exist_ok=True)
    target = dest_dir / f"runtime-{arch}-{release_tag}"
    if target.is_file() and _sha256_file(target) == expected_sha:
        return target

    partial = target.with_name(target.name + ".partial")
    request = urllib.request.Request(entry["url"], headers={"User-Agent": "LocalSR-build/1"})
    with urllib.request.urlopen(request, timeout=120) as response, partial.open("wb") as out:
        shutil.copyfileobj(response, out)
    actual_sha = _sha256_file(partial)
    if actual_sha != expected_sha:
        partial.unlink(missing_ok=True)
        raise SystemExit(
            f"pinned AppImage runtime {entry['url']} SHA-256 mismatch: "
            f"{actual_sha} != {expected_sha}"
        )
    partial.chmod(0o755)
    partial.replace(target)
    return target


def _repack_linux_appimages_with_system_mksquashfs(
    bundle_root: Path,
    *,
    target: str | None = None,
    runtime_path: Path | None = None,
    engine_dir: Path | None = None,
) -> list[Path]:
    """Rebuild Linux AppImage payloads with system gzip-capable mksquashfs.

    Current appimagetool builds bundle a zstd-only mksquashfs.  Large ROCm
    payloads have hit zstd squashfs corruption during extraction, so let Tauri
    create the AppDir/runtime and replace only the SquashFS image with the
    distro-provided mksquashfs from the release runner.  When ``engine_dir`` is
    provided, stage the self-contained worker engine here after linuxdeploy has
    finished so linuxdeploy never rewrites engine ELF RPATHs.
    """
    if not sys.platform.startswith("linux"):
        return []

    appimage_dir = bundle_root / "appimage"
    if not appimage_dir.is_dir():
        return []

    mksquashfs = shutil.which("mksquashfs")
    if mksquashfs is None:
        raise SystemExit("mksquashfs is required to repack Linux AppImage payloads")

    appdirs = sorted(path for path in appimage_dir.glob("*.AppDir") if path.is_dir())
    images = sorted(path for path in appimage_dir.glob("*.AppImage") if path.is_file())
    if images and len(appdirs) != 1:
        raise RuntimeError(
            f"expected one AppDir next to AppImage output, found {len(appdirs)} in {appimage_dir}"
        )
    if not images:
        return []

    appdir = appdirs[0]
    if engine_dir is not None:
        staged_engine = stage_engine_into_appdir(appdir, engine_dir)
        print(
            f"Staged untouched engine into {staged_engine.relative_to(appdir)} after linuxdeploy.",
            flush=True,
        )
    removed = prune_patent_encumbered_media(appdir)
    if removed:
        print(
            f"Removed {len(removed)} patent-encumbered media plugin/library files from the AppDir.",
            flush=True,
        )
    for path in prune_unused_pixbuf_loaders(appdir):
        print(f"Removed unused image loader file {path.relative_to(appdir)}.", flush=True)
    for helper in remove_unused_gstreamer_helpers(appdir):
        print(
            f"Removed unused GStreamer helper {helper.relative_to(appdir)} from the AppDir.",
            flush=True,
        )
    verify_linux_gstreamer_bundle(appdir)
    playback = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "verify_appimage_gstreamer.py"),
            "--appdir",
            str(appdir),
        ],
        capture_output=True,
        text=True,
    )
    if playback.returncode != 0:
        raise SystemExit(playback.stdout + playback.stderr)
    print(playback.stdout.strip(), flush=True)
    for library in remove_host_provided_libraries(appdir):
        print(f"Removed host-provided {library.relative_to(appdir)} from the AppDir.", flush=True)
    copies = remove_engine_library_copies(appdir)
    print(
        f"Removed {len(copies)} copies of engine libraries from usr/lib: "
        + ", ".join(path.name for path in copies),
        flush=True,
    )
    for dev_file in prune_appdir_dev_artifacts(appdir):
        print(
            f"Removed -dev build artifact {dev_file.relative_to(appdir)} from the AppDir.",
            flush=True,
        )
    xpu_check = verify_staged_xpu_runtime(appdir)
    if xpu_check is not None:
        print(
            f"Verified {xpu_check['xpu_runtime_library_count']} bundled Intel XPU runtime "
            "libraries against wheel RECORD SHA-256 hashes.",
            flush=True,
        )
    verify = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts" / "verify_codec_allowlist.py"),
            "--tree",
            str(appdir),
        ],
        capture_output=True,
        text=True,
    )
    if verify.returncode != 0:
        raise SystemExit(
            "AppImage contents violate packaging/ffmpeg/codec-policy.json:\n"
            + verify.stdout
            + verify.stderr
        )
    verify_no_forbidden_appdir_libraries(appdir)
    notices = stage_host_package_notices(appdir)
    if notices:
        print(
            f"Staged the Debian copyright files of {len(notices)} bundled Ubuntu packages "
            "in usr/share/doc.",
            flush=True,
        )
    updated_desktops = inject_appimage_desktop_metadata(
        appdir,
        version=appimage_build_version(),
        arch=appimage_arch(target),
    )
    if updated_desktops:
        print(
            "Updated AppImage desktop metadata in: "
            + ", ".join(str(path.relative_to(appdir)) for path in updated_desktops),
            flush=True,
        )
    update_info = appimage_update_information()
    pinned_runtime_bytes = runtime_path.read_bytes() if runtime_path is not None else None
    repacked: list[Path] = []
    for image in images:
        squashfs = image.with_name(f"{image.name}.localsr-repacked.squashfs")
        replacement = image.with_name(f"{image.name}.localsr-repacked")
        squashfs.unlink(missing_ok=True)
        replacement.unlink(missing_ok=True)
        run(
            [
                mksquashfs,
                str(appdir),
                str(squashfs),
                "-noappend",
                "-comp",
                LINUX_APPIMAGE_PAYLOAD_COMPRESSOR,
                "-no-duplicates",
            ]
        )
        if pinned_runtime_bytes is not None:
            runtime = bytearray(pinned_runtime_bytes)
            if update_info is not None:
                _write_elf_upd_info(runtime, update_info)
            replacement.write_bytes(runtime)
        elif update_info is not None:
            offset = _find_appimage_squashfs_offset(image)
            with image.open("rb") as stream:
                runtime = bytearray(stream.read(offset))
            if len(runtime) != offset:
                raise RuntimeError(f"truncated AppImage runtime in {image.name}")
            _write_elf_upd_info(runtime, update_info)
            replacement.write_bytes(runtime)
        else:
            offset = _find_appimage_squashfs_offset(image)
            _copy_bytes(image, replacement, limit=offset)
        _copy_bytes(squashfs, replacement)
        replacement.chmod(image.stat().st_mode | 0o111)
        replacement.replace(image)
        squashfs.unlink(missing_ok=True)
        if update_info is not None and read_appimage_update_information(image) != update_info:
            raise RuntimeError(f"failed to verify .upd_info in {image.name}")
        repacked.append(image)
        print(
            f"Repacked {image.name} AppImage payload with "
            f"{LINUX_APPIMAGE_PAYLOAD_COMPRESSOR} via system mksquashfs.",
            flush=True,
        )
    return repacked


def _prune_linux_deb_packages(bundle_root: Path) -> list[Path]:
    """Apply ``prune_patent_encumbered_media`` to Linux ``.deb`` bundles.

    Tauri 2.13.0's Debian bundler unconditionally downloads and bundles
    ``usr/lib/<productName>/gstreamer-1.0/libgsttauriasset.so``. LocalSR's
    Linux GUI plays every ``<video>`` and ``<audio>`` stream through the
    loopback HTTP ``MediaServer`` rather than ``asset://``, and the AppImage
    path already strips ``libgsttauriasset.so`` via
    ``LINUX_GSTREAMER_PLUGIN_ALLOWLIST``. Pruning ``.deb`` payloads through
    the same allowlist keeps both Linux formats consistent and avoids shipping
    an unused plugin that opens ``asset://`` paths outside
    ``assetProtocol.scope``.
    """
    if not sys.platform.startswith("linux"):
        return []

    deb_dir = bundle_root / "deb"
    if not deb_dir.is_dir():
        return []

    packages = sorted(path for path in deb_dir.glob("*.deb") if path.is_file())
    if not packages:
        return []

    dpkg_deb = shutil.which("dpkg-deb")
    if dpkg_deb is None:
        raise SystemExit("dpkg-deb is required to prune Linux .deb packages")

    pruned: list[Path] = []
    for package in packages:
        with tempfile.TemporaryDirectory(prefix=f".{package.name}.prune-", dir=deb_dir) as tmp:
            repack_dir = Path(tmp) / "tree"
            run([dpkg_deb, "-R", str(package), str(repack_dir)])
            removed = prune_patent_encumbered_media(repack_dir)
            if not removed:
                continue
            removed_rel = {path.relative_to(repack_dir).as_posix() for path in removed}
            for plugin_dir in sorted(
                {path.parent for path in removed if path.parent.name == "gstreamer-1.0"}
            ):
                if plugin_dir.is_dir() and not any(plugin_dir.iterdir()):
                    plugin_dir.rmdir()
            md5sums = repack_dir / "DEBIAN" / "md5sums"
            if md5sums.is_file():
                kept_lines = [
                    line
                    for line in md5sums.read_text(encoding="utf-8").splitlines(keepends=True)
                    if len(line.split("  ", 1)) != 2
                    or line.split("  ", 1)[1].strip().removeprefix("./") not in removed_rel
                ]
                md5sums.write_text("".join(kept_lines), encoding="utf-8")
            replacement = package.with_name(f"{package.name}.localsr-pruned")
            replacement.unlink(missing_ok=True)
            try:
                run([dpkg_deb, "--root-owner-group", "-b", str(repack_dir), str(replacement)])
                replacement.replace(package)
            finally:
                replacement.unlink(missing_ok=True)
            pruned.append(package)
            print(
                f"Removed {len(removed)} disallowed media plugin/library file(s) from "
                f"{package.name}.",
                flush=True,
            )
    return pruned


def npm_executable() -> str:
    """Resolve npm to a directly executable path on every supported host."""

    executable = shutil.which("npm")
    if executable:
        return executable
    raise SystemExit("npm is missing. Install the locked frontend toolchain first.")


def worker_executable() -> Path:
    name = "localsr-worker.exe" if windows_host() else "localsr-worker"
    return ENGINE_DIR / name


def worker_target_arch(target: str | None) -> str | None:
    if not target:
        return None
    if target.startswith("aarch64-"):
        return "arm64"
    if target.startswith("x86_64-"):
        return "x86_64"
    return None


def effective_target_arch(target: str | None = None) -> str:
    """Return the normalized target architecture (`arm64` or `x86_64`)."""
    if explicit := worker_target_arch(target):
        return explicit
    machine = platform.machine().strip().lower()
    if machine in ("aarch64", "arm64"):
        return "arm64"
    if machine in ("x86_64", "amd64"):
        return "x86_64"
    return machine


def supports_edit_runtime(platform_name: str | None = None, arch: str | None = None) -> bool:
    """Whether a native sd-cli editing runtime is bundled for this platform and architecture.

    Windows on ARM64 has no prebuilt sd-cli binary, and the Intel Mac legacy edition omits
    the editing runtime; keep editing features absent the way any missing engine feature is
    gated (docs/design/080-ui.md W-32).
    """
    resolved_platform = sys.platform if platform_name is None else platform_name
    resolved_arch = effective_target_arch() if arch is None else arch
    if resolved_platform == "win32" and resolved_arch == "arm64":
        return False
    if resolved_platform == "darwin" and resolved_arch == "x86_64":
        return False
    return True


def edit_runtime_backend(platform_name: str, hip: str | None, cuda: str | None) -> str:
    """The editing runtime a worker build bundles, from the platform and its PyTorch: Metal on
    a Mac, the edition's GPU runtime with CUDA or ROCm (Vulkan on Linux, build_edit_runtime),
    and the CPU runtime for every other edition (CPU, DirectML, Intel XPU). On those FLUX.2
    klein 4B edits on the CPU (edit_memory.on_device)."""
    if platform_name == "darwin":
        return "MPS"
    return "ROCM" if hip else "CUDA" if cuda else "CPU"


MLX_COMPONENT_SCHEMA = 1
MLX_EXCLUDED_PREFIXES = ("include/", "lib/cmake/", "share/")
_MACHO_MAGICS = {
    bytes.fromhex(value)
    for value in ("cffaedfe", "cefaedfe", "feedfacf", "feedface", "cafebabe", "cafebabf")
}


def _is_macho_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    with path.open("rb") as stream:
        return stream.read(4) in _MACHO_MAGICS


def _ensure_mlx_rpaths(stage_root: Path) -> None:
    """Ensure libmlx.dylib resolves sibling libraries (e.g. libjaccl.dylib) via @loader_path."""
    if sys.platform != "darwin":
        return
    libmlx = stage_root / "mlx" / "lib" / "libmlx.dylib"
    if not _is_macho_file(libmlx):
        return
    deps = subprocess.run(
        ["otool", "-L", str(libmlx)], capture_output=True, text=True, check=True
    ).stdout
    if "@rpath/" not in deps:
        return
    load_cmds = subprocess.run(
        ["otool", "-l", str(libmlx)], capture_output=True, text=True, check=True
    ).stdout
    if "path @loader_path " in load_cmds:
        return
    subprocess.run(
        ["install_name_tool", "-add_rpath", "@loader_path", str(libmlx)],
        check=True,
        capture_output=True,
        text=True,
    )


def _sign_mlx_stage(stage_root: Path, signing_identity: str | None) -> int:
    """Code-sign every Mach-O binary inside the staged MLX runtime tree."""
    if sys.platform != "darwin":
        return 0
    macho_files = sorted(path for path in stage_root.rglob("*") if _is_macho_file(path))
    if not macho_files:
        return 0
    identity = signing_identity.strip() if signing_identity else "-"
    if identity != "-":
        sys.path.insert(0, str(ROOT / "scripts"))
        from sign_macos_keychain import sign as sign_developer_id

        for path in macho_files:
            sign_developer_id(path, identity)
    else:
        for path in macho_files:
            subprocess.run(
                ["codesign", "--force", "--sign", "-", str(path)],
                check=True,
                capture_output=True,
                text=True,
            )
    return len(macho_files)


def _discover_mlx_sources() -> tuple[Path, list[Path], str]:
    spec = importlib.util.find_spec("mlx")
    locations = spec.submodule_search_locations if spec is not None else None
    if not locations:
        raise RuntimeError("MLX is not installed in the build Python environment")
    mlx_dir = Path(locations[0]).resolve(strict=True)
    mlx_version = importlib.metadata.version("mlx")
    dist_infos: list[Path] = []
    for dist_name in ("mlx", "mlx-metal"):
        try:
            dist = importlib.metadata.distribution(dist_name)
        except importlib.metadata.PackageNotFoundError:
            continue
        dist_path = getattr(dist, "_path", None)
        if dist_path is not None and Path(dist_path).is_dir():
            dist_infos.append(Path(dist_path).resolve())
    return mlx_dir, dist_infos, mlx_version


def _stage_mlx_tree(stage_root: Path, mlx_package_dir: Path, dist_info_dirs: list[Path]) -> None:
    mlx_root = mlx_package_dir.resolve(strict=True)
    for src in sorted(mlx_root.rglob("*")):
        if src.is_dir():
            continue
        rel = src.relative_to(mlx_root).as_posix()
        if rel.startswith(MLX_EXCLUDED_PREFIXES):
            continue
        parts = rel.split("/")
        if "__pycache__" in parts or src.suffix in (".pyc", ".pyo") or src.name == ".DS_Store":
            continue
        if src.is_symlink():
            target = src.resolve(strict=True)
            if not target.is_relative_to(mlx_root) or not target.is_file():
                raise ValueError(f"unsafe symlink in mlx package: {rel}")
            src = target
        elif not src.is_file():
            continue
        dst = stage_root / "mlx" / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)

    for dist_dir in dist_info_dirs:
        dist_root = dist_dir.resolve(strict=True)
        for src in sorted(dist_root.rglob("*")):
            if src.is_dir() or src.is_symlink() or not src.is_file():
                continue
            rel = src.relative_to(dist_root).as_posix()
            if "/licenses/third_party" in rel or rel.startswith("licenses/third_party"):
                continue
            if src.name == ".DS_Store":
                continue
            dst = stage_root / dist_root.name / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)

    required = (
        stage_root / "mlx" / "lib" / "libmlx.dylib",
        stage_root / "mlx" / "lib" / "mlx.metallib",
    )
    missing = [str(p.relative_to(stage_root)) for p in required if not p.is_file()]
    if missing:
        raise RuntimeError(f"MLX component is missing required runtime files: {missing}")


def build_mlx_component_archive(
    output_dir: Path,
    *,
    prefix: str | None = None,
    mlx_package_dir: Path | None = None,
    dist_info_dirs: list[Path] | None = None,
    version: str | None = None,
    mlx_version: str | None = None,
    python_abi: str | None = None,
    protocol_version: int | None = None,
    target_arch: str | None = None,
    signing_identity: str | None = None,
    verify_deployment: bool = True,
) -> Path:
    """Package the macOS MLX runtime into a separate verifiable tar.gz archive + manifest."""
    if mlx_package_dir is None or dist_info_dirs is None or mlx_version is None:
        discovered_dir, discovered_dists, discovered_ver = _discover_mlx_sources()
        mlx_package_dir = mlx_package_dir or discovered_dir
        dist_info_dirs = discovered_dists if dist_info_dirs is None else dist_info_dirs
        mlx_version = mlx_version or discovered_ver

    resolved_version = version or appimage_build_version()
    resolved_abi = python_abi or f"cp{sys.version_info.major}{sys.version_info.minor}"
    if protocol_version is None:
        sys.path.insert(0, str(ROOT / "scripts"))
        from release_targets import protocol_version as current_protocol_version

        resolved_protocol = current_protocol_version()
    else:
        resolved_protocol = protocol_version

    resolved_prefix = prefix or f"LocalSR-v{resolved_version}-macOS-arm64-mlx"
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._+-]*", resolved_prefix):
        raise ValueError(f"invalid MLX component prefix: {resolved_prefix!r}")

    output_dir.mkdir(parents=True, exist_ok=True)
    archive_name = f"{resolved_prefix}.tar.gz"
    manifest_name = f"{resolved_prefix}.mlx-component.json"
    archive_path = output_dir / archive_name
    manifest_path = output_dir / manifest_name

    with tempfile.TemporaryDirectory(prefix="localsr-mlx-stage-") as temp_name:
        stage_root = Path(temp_name)
        _stage_mlx_tree(stage_root, mlx_package_dir, dist_info_dirs)
        if target_arch and sys.platform == "darwin":
            run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "thin_macho_binaries.py"),
                    str(stage_root),
                    target_arch,
                ]
            )
        _ensure_mlx_rpaths(stage_root)
        if verify_deployment and sys.platform == "darwin":
            run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_macos_deployment.py"),
                    "--minimum",
                    "14.0",
                    "--tree",
                    str(stage_root),
                ]
            )
        signed_count = _sign_mlx_stage(stage_root, signing_identity)
        if signed_count:
            print(
                f"Signed {signed_count} MLX Mach-O binary file(s) with "
                f"{signing_identity or 'ad-hoc identity'}.",
                flush=True,
            )

        staged_files = sorted(
            (path for path in stage_root.rglob("*") if path.is_file() and not path.is_symlink()),
            key=lambda p: p.relative_to(stage_root).as_posix().encode("utf-8"),
        )
        listed_files: list[dict[str, object]] = []
        unpacked_bytes = 0
        with (
            archive_path.open("wb") as raw_out,
            gzip.GzipFile(fileobj=raw_out, mode="wb", compresslevel=6, mtime=0) as gz_out,
            tarfile.open(fileobj=gz_out, mode="w|", format=tarfile.PAX_FORMAT) as archive,
        ):
            for path in staged_files:
                rel = path.relative_to(stage_root).as_posix()
                data = path.read_bytes()
                digest = hashlib.sha256(data).hexdigest()
                info = archive.gettarinfo(str(path), arcname=rel)
                info.uid = info.gid = info.mtime = 0
                info.uname = info.gname = ""
                with path.open("rb") as src_stream:
                    archive.addfile(info, src_stream)
                unpacked_bytes += len(data)
                listed_files.append({"path": rel, "size": len(data), "sha256": digest})

    archive_digest = hashlib.sha256()
    with archive_path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            archive_digest.update(chunk)
    archive_sha256 = archive_digest.hexdigest()
    archive_size = archive_path.stat().st_size

    safe_mlx_ver = re.sub(r"[^A-Za-z0-9_-]", "", mlx_version) or "0"
    component_id = f"mlx-{safe_mlx_ver}-{resolved_abi}-macos-aarch64-{archive_sha256[:12]}"
    manifest = {
        "schema_version": MLX_COMPONENT_SCHEMA,
        "component": "mlx",
        "format": "tar.gz",
        "version": resolved_version,
        "mlx_version": mlx_version,
        "python_abi": resolved_abi,
        "os": "macos",
        "arch": "aarch64",
        "protocol_version": resolved_protocol,
        "component_id": component_id,
        "archive": {
            "filename": archive_name,
            "size": archive_size,
            "sha256": archive_sha256,
        },
        "file_count": len(listed_files),
        "unpacked_bytes": unpacked_bytes,
        "files": listed_files,
    }
    manifest_path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"Built separate MLX component archive {archive_name} "
        f"({archive_size / 1e6:.1f} MB compressed, {unpacked_bytes / 1e6:.1f} MB unpacked).",
        flush=True,
    )
    return manifest_path


def build_worker(
    target: str | None = None,
    private_preview_media: bool = False,
    *,
    separate_mlx: bool = False,
) -> None:
    if shutil.which("pyinstaller") is None:
        try:
            import PyInstaller  # noqa: F401
        except ImportError as error:
            raise SystemExit(
                "PyInstaller is missing. Install the package build dependencies first: "
                "python -m pip install -e '.[package,video,face]'"
            ) from error
    # Refuse to freeze a media runtime with GPL or patent-licensed codecs (for
    # example PyPI's PyAV wheels, which include x264/x265). Build the LGPL runtime
    # with packaging/ffmpeg/build_lgpl_media.py and install it first.
    if private_preview_media:
        print(
            "WARNING: private preview build without the licensing-clean media runtime. "
            "Never distribute this package.",
            flush=True,
        )
    else:
        run(
            [
                sys.executable,
                str(ROOT / "scripts" / "verify_codec_allowlist.py"),
                "--python-env",
                sys.executable,
            ]
        )
    WORKER_DIST.mkdir(parents=True, exist_ok=True)
    WORKER_WORK.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    if private_preview_media:
        environment["LOCALSR_PRIVATE_PREVIEW_MEDIA"] = "1"
    if separate_mlx and sys.platform == "darwin":
        environment["LOCALSR_SEPARATE_MLX"] = "1"
    target_arch = worker_target_arch(target)
    resolved_arch = effective_target_arch(target)
    if target_arch:
        environment["LOCALSR_TARGET_ARCH"] = target_arch
    elif sys.platform == "win32" and resolved_arch == "arm64":
        environment["LOCALSR_TARGET_ARCH"] = "arm64"
    if supports_edit_runtime(sys.platform, resolved_arch):
        import torch
        from build_edit_runtime import build as build_edit_runtime

        editing_backend = edit_runtime_backend(sys.platform, torch.version.hip, torch.version.cuda)
        build_edit_runtime(editing_backend, ROOT / ".cache/edit-runtime", arch=target_arch)
    else:
        environment["LOCALSR_OMIT_EDIT_RUNTIME"] = "1"
        print(
            f"Omitting the native editing runtime on {sys.platform}/{resolved_arch} "
            "(editing features stay gated by missing runtime).",
            flush=True,
        )
    run(
        [
            sys.executable,
            "-m",
            "PyInstaller",
            "--noconfirm",
            "--clean",
            "--distpath",
            str(WORKER_DIST),
            "--workpath",
            str(WORKER_WORK),
            str(ROOT / "packaging" / "tauri_worker.spec"),
        ],
        cwd=ROOT,
        env=environment,
    )
    if target_arch and sys.platform == "darwin":
        run(
            [
                sys.executable,
                str(ROOT / "scripts" / "thin_macho_binaries.py"),
                str(WORKER_DIST),
                target_arch,
            ],
            cwd=ROOT,
            env=environment,
        )
    executable = worker_executable()
    if not executable.is_file():
        raise SystemExit(f"worker build did not create {executable}")
    if sys.platform == "darwin":
        build_media_helper(target_arch)
    elif sys.platform == "win32":
        from build_windows_media_helper import build

        build(ENGINE_DIR / "localsr-media.exe", arch=resolved_arch, force=True)
    if sys.platform.startswith("linux"):
        use_distribution_libraries()


# Symbol prefixes the swapped libraries export, for the link check below.
DISTRIBUTION_SYMBOLS = re.compile(r"undefined symbol: (numa_|elf|gelf_|dwarf_|dwfl_|dwelf_)")


def use_distribution_libraries() -> list[Path]:
    """Replace bundled LGPL system libraries with the build host's Ubuntu copies.

    PyTorch's ROCm wheel carries libnuma and libelf built on AlmaLinux, whose exact
    sources are not published beside them. The host's copies have the same sonames, and
    their Ubuntu source packages go into the source bundle, which refuses any other copy.
    ``ldd -r`` then proves every library that uses them still finds each symbol.
    """
    from build_source_bundle import (
        DISTRIBUTION_ONLY_LIBRARIES,
        distribution_library,
        host_library_path,
    )

    # CI links build/ to a larger disk, so compare fully resolved paths throughout.
    engine = ENGINE_DIR.resolve()
    replaced: list[Path] = []
    for bundled in sorted(engine.rglob("*")):
        soname = distribution_library(bundled)
        if soname is None:
            continue
        real = bundled.resolve()
        if real in replaced or not real.is_file():
            continue
        host = host_library_path(soname)
        if host is None:
            raise SystemExit(
                f"the worker bundles {soname} as {bundled.name}; install the Ubuntu package "
                "that provides it on the build host so its copy can be swapped in"
            )
        real.chmod(real.stat().st_mode | 0o200)
        shutil.copyfile(host.resolve(), real)
        replaced.append(real)
        print(
            f"Replaced {bundled.relative_to(engine)} ({soname}) with the host's {host}", flush=True
        )
    if not replaced:
        return replaced
    library_dirs = sorted({str(path.parent) for path in engine.rglob("*.so*") if path.is_file()})
    environment = {**os.environ, "LD_LIBRARY_PATH": os.pathsep.join(library_dirs)}
    names = {path.name for path in replaced} | set(DISTRIBUTION_ONLY_LIBRARIES)
    for library in sorted(engine.rglob("*.so*")):
        if not library.is_file() or library.is_symlink():
            continue
        dynamic = subprocess.run(
            ["readelf", "-d", str(library)], capture_output=True, text=True, check=False
        ).stdout
        if not any(f"[{name}]" in dynamic for name in names):
            continue
        linked = subprocess.run(
            ["ldd", "-r", str(library)], capture_output=True, text=True, env=environment
        )
        problems = [
            line.strip()
            for line in (linked.stdout + linked.stderr).splitlines()
            if DISTRIBUTION_SYMBOLS.search(line)
            or ("not found" in line and any(name in line for name in names))
        ]
        if problems:
            raise SystemExit(
                f"{library.relative_to(engine)} does not link against the host's "
                "libraries:\n  " + "\n  ".join(problems)
            )
        print(f"Link check passed: {library.relative_to(engine)}", flush=True)
    return replaced


def build_media_helper(target_arch: str | None) -> None:
    """Place localsr-media, the bridge to macOS's own codecs, next to the worker."""
    from build_media_helper import build

    build(ENGINE_DIR / "localsr-media", arch=target_arch, force=True)


PREVIOUS_APP_FILES = ("engine-chunks.exe",)


def write_windows_installer_hooks(
    *, base_hook: Path | None = None, include_shipped: bool = False
) -> Path:
    """The NSIS hooks of a Windows edition: its own hook file (`installer.nsh` or
    `engine-payload.nsh`) plus the release-list engine entries (`LOCALSR_PREVIOUS_ENGINE_ENTRIES`).

    For CPU/DirectML (`include_shipped=False`), Tauri removes this release's bundled engine
    files via `{{#each resources}}` and `LOCALSR_PREVIOUS_ENGINE_ENTRIES` covers only files
    earlier releases placed that this release no longer ships. For CUDA (`include_shipped=True`),
    the external engine is not in `{{#each resources}}`, so `LOCALSR_PREVIOUS_ENGINE_ENTRIES`
    removes this release's engine files, `localsr-engine-id.txt`, earlier releases' engine files,
    their empty folders, and an empty `engine` folder itself — never following links and never
    removing files that no release placed (such as user exports).
    """
    from previous_engine_files import (
        INSTALLER_WRITTEN,
        grouped_by_old_folder,
        previous_engine_entries,
        read_list,
    )

    history = ROOT / "packaging" / "windows" / "previous-engine-files.txt"
    if not history.is_file():
        raise SystemExit(f"missing the list of earlier engine files: {history}")
    shipped = [
        path.relative_to(ENGINE_DIR).as_posix() for path in ENGINE_DIR.rglob("*") if path.is_file()
    ]
    if include_shipped:
        files, folders = previous_engine_entries(
            read_list(history) | set(shipped) | INSTALLER_WRITTEN, ()
        )
    else:
        files, folders = previous_engine_entries(read_list(history), shipped)

    def nsis(path: str) -> str:
        # NSIS reads "$" as the start of a variable; "$$" is the character itself.
        return "engine\\" + path.replace("/", "\\").replace("$", "$$")

    hook_file = base_hook or (ROOT / "packaging" / "windows" / "installer.nsh")
    lines = [
        "; Generated by scripts/build_tauri_preview.py for this build.",
        f'!include "{hook_file}"',
        "; Files and then folders earlier releases placed in the engine folder that this",
        "; release does not ship (packaging/windows/previous-engine-files.txt). The entries of",
        "; a folder this release does not have are looked at only when that folder exists.",
        "!macro LOCALSR_PREVIOUS_ENGINE_ENTRIES",
    ]
    for group, entries in grouped_by_old_folder(files, folders):
        if group is not None:
            lines.append(f'  ${{If}} ${{FileExists}} "$INSTDIR\\{nsis(group)}\\*.*"')
        for path, is_folder in entries:
            lines += [
                f'  Push "{nsis(path)}"',
                f'  Push "{1 if is_folder else 0}"',
                "  Call un.DeletePreviousEngineEntry",
            ]
        if group is not None:
            lines.append("  ${EndIf}")
    # Program files earlier releases placed next to LocalSR.exe that this one does not ship.
    # 0.7.x bundled the engine-chunks release tool as a second binary (Tauri ships every
    # [[bin]]); it needs the release-tools feature since 0.8.0, so an update left it behind.
    for name in PREVIOUS_APP_FILES:
        lines += [f'  Push "{name}"', '  Push "0"', "  Call un.DeletePreviousEngineEntry"]
    if include_shipped:
        lines += [
            '  Push "engine"',
            '  Push "1"',
            "  Call un.DeletePreviousEngineEntry",
        ]
    lines.append("!macroend")
    hooks = CONFIG_PATH.parent / "windows-installer-hooks.nsh"
    hooks.parent.mkdir(parents=True, exist_ok=True)
    # With a byte-order mark NSIS reads the file as UTF-8 whatever the build machine's code page.
    hooks.write_text("\n".join(lines) + "\n", encoding="utf-8-sig", newline="\n")
    print(
        f"Uninstaller also removes {len(files)} files and {len(folders)} folders "
        "from the engine release list",
        flush=True,
    )
    return hooks


def write_bundle_overlay(
    *,
    require_signing: bool = False,
    payload: Path | None = None,
    include_engine: bool = True,
    target: str | None = None,
) -> None:
    if not ENGINE_DIR.is_dir():
        raise SystemExit(f"missing worker engine directory: {ENGINE_DIR}")
    rust_notices = ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md"
    if not rust_notices.is_file():
        raise SystemExit(f"missing Rust crate notices file: {rust_notices}")
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    resources: dict[str, str] = {
        (ROOT / "LICENSE").as_posix(): "LICENSE",
        (ROOT / "LICENSE-EXCEPTIONS").as_posix(): "LICENSE-EXCEPTIONS",
        (ROOT / "THIRD_PARTY_NOTICES.md").as_posix(): "THIRD_PARTY_NOTICES.md",
        rust_notices.as_posix(): "RUST_CRATES_NOTICES.md",
    }
    if windows_host():
        # The Windows engine carries Microsoft's Visual C++ runtime, whose licence asks that end
        # users agree to terms protecting it: the installer shows this file as its licence page
        # (Tauri's bundle > licenseFile; only NSIS is built on Windows), and it is installed too.
        resources[WINDOWS_LICENCE_TERMS.as_posix()] = WINDOWS_LICENCE_TERMS.name
    if include_engine and payload is None:
        resources = {f"{ENGINE_DIR.as_posix()}/": "engine/", **resources}
    bundle: dict[str, object] = {"resources": resources}
    if windows_host():
        bundle["licenseFile"] = WINDOWS_LICENCE_TERMS.as_posix()
    if payload is not None:
        resources[payload.as_posix()] = "engine-payload.json"
        bundle["windows"] = {
            "nsis": {
                "installerHooks": str(
                    write_windows_installer_hooks(
                        base_hook=ROOT / "packaging/windows/engine-payload.nsh",
                        include_shipped=True,
                    )
                )
            }
        }
    elif sys.platform == "win32":
        bundle["windows"] = {"nsis": {"installerHooks": str(write_windows_installer_hooks())}}
    if sys.platform == "darwin":
        from importlib.metadata import version

        # Torch 2.13 and later ARM wheels have a macOS 14 deployment floor; the Intel Mac
        # legacy edition (torch 2.2.2) keeps the same macOS 14 minimumSystemVersion.
        resolved_arch = effective_target_arch(target)
        release = tuple(int(part) for part in re.findall(r"\d+", version("torch"))[:2])
        if release >= (2, 13) or resolved_arch == "x86_64":
            bundle["macOS"] = {"minimumSystemVersion": "14.0"}
        apple_signing = os.environ.get("APPLE_SIGNING_IDENTITY") or os.environ.get(
            "APPLE_CERTIFICATE"
        )
        apple_id_notary = all(
            os.environ.get(name) for name in ("APPLE_ID", "APPLE_PASSWORD", "APPLE_TEAM_ID")
        )
        api_notary = all(
            os.environ.get(name)
            for name in ("APPLE_API_KEY", "APPLE_API_ISSUER", "APPLE_API_KEY_PATH")
        )
        if require_signing and not (apple_signing and (apple_id_notary or api_notary)):
            raise SystemExit("production macOS signing and notarization credentials are required")
        if not apple_signing and resolved_arch != "x86_64":
            # Tauri recommends a final ad-hoc seal for credential-free Apple
            # Silicon previews. On x86_64 the ad-hoc seal fails; real signing replaces it.
            bundle.setdefault("macOS", {}).update({"signingIdentity": "-"})
    if windows_host():
        thumbprint = os.environ.get("WINDOWS_CERTIFICATE_THUMBPRINT", "").strip()
        timestamp_url = os.environ.get("WINDOWS_TIMESTAMP_URL", "").strip()
        if require_signing and (not thumbprint or not timestamp_url):
            raise SystemExit(
                "WINDOWS_CERTIFICATE_THUMBPRINT and WINDOWS_TIMESTAMP_URL are required"
            )
        if thumbprint and timestamp_url:
            bundle.setdefault("windows", {}).update(
                {
                    "certificateThumbprint": thumbprint,
                    "digestAlgorithm": "sha256",
                    "timestampUrl": timestamp_url,
                }
            )
    CONFIG_PATH.write_text(
        json.dumps(
            {
                "bundle": bundle,
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--debug", action="store_true", help="Build an unoptimized desktop binary")
    parser.add_argument("--skip-worker", action="store_true", help="Reuse an existing engine build")
    parser.add_argument("--skip-checks", action="store_true")
    parser.add_argument(
        "--require-signing",
        action="store_true",
        help="Refuse release bundles unless platform production signing is configured",
    )
    parser.add_argument(
        "--private-preview-media",
        action="store_true",
        help="Allow a media runtime outside the codec policy for a never-distributed preview",
    )
    parser.add_argument("--target", help="Native Rust target triple")
    parser.add_argument(
        "--external-engine-prefix",
        help="Create adjacent engine payloads for NSIS (the CUDA and ROCm editions)",
    )
    parser.add_argument(
        "--separate-mlx",
        action="store_true",
        help="Omit MLX from the macOS worker and package it as a separate verifiable on-demand component archive",
    )
    parser.add_argument(
        "--mlx-output",
        type=Path,
        help="Output directory for the separate MLX component archive and manifest",
    )
    bundle_mode = parser.add_mutually_exclusive_group()
    bundle_mode.add_argument(
        "--bundles",
        help="Comma-separated Tauri bundle formats (for example dmg, nsis, or appimage)",
    )
    bundle_mode.add_argument(
        "--no-bundle", action="store_true", help="Compile without an installer"
    )
    args = parser.parse_args()
    if args.private_preview_media and args.require_signing:
        parser.error("--private-preview-media can never be combined with a signed release build")

    separate_mlx = args.separate_mlx or os.environ.get("LOCALSR_SEPARATE_MLX") == "1"
    if separate_mlx and sys.platform != "darwin":
        parser.error("--separate-mlx is only supported on macOS")

    run([sys.executable, str(ROOT / "scripts" / "export_desktop_catalog.py")])
    run([sys.executable, str(ROOT / "scripts" / "export_desktop_steps.py")])
    if not args.skip_worker:
        build_worker(args.target, args.private_preview_media, separate_mlx=separate_mlx)
    if separate_mlx:
        signing_identity = os.environ.get("APPLE_SIGNING_IDENTITY", "").strip() or None
        if args.require_signing and not (
            signing_identity and signing_identity.startswith("Developer ID Application:")
        ):
            raise SystemExit(
                "APPLE_SIGNING_IDENTITY (Developer ID Application) is required to sign the separate MLX component"
            )
        mlx_out = args.mlx_output or (BUILD_ROOT / "mlx-component")
        build_mlx_component_archive(
            mlx_out,
            target_arch=worker_target_arch(args.target),
            signing_identity=signing_identity,
        )
    payload = None
    if args.external_engine_prefix:
        if not windows_host() or args.bundles != "nsis":
            parser.error("external engine payloads require a Windows NSIS build")
        from prepare_engine_payload import prepare
        from release_targets import (
            engine_id as compute_engine_id,
        )
        from release_targets import (
            protocol_version,
        )
        from release_targets import (
            target as release_target,
        )
        from release_targets import (
            version as release_version,
        )

        output = BUILD_ROOT / "engine-payload"
        if output.exists():
            shutil.rmtree(output)
        # CI names the edition's engine (release_targets.py --update-env, for CUDA and ROCm);
        # a local build without it is the CUDA edition.
        eid = os.environ.get("LOCALSR_ENGINE_ID") or compute_engine_id(
            release_target("windows-x86_64-cuda"),
            os.environ.get("GITHUB_SHA")
            or subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip(),
        )
        payload = prepare(
            ENGINE_DIR,
            output,
            args.external_engine_prefix,
            version=release_version(),
            os_name="windows",
            arch="x86_64",
            backend=external_payload_backend(),
            protocol_version=protocol_version(),
            engine_id=eid,
        )
    defer_engine_for_appimage = _is_linux_appimage_only_bundle(args.bundles)
    includes_appimage = _includes_linux_appimage_bundle(args.bundles, no_bundle=args.no_bundle)
    includes_deb = _includes_linux_deb_bundle(args.bundles, no_bundle=args.no_bundle)
    write_bundle_overlay(
        require_signing=args.require_signing,
        payload=payload,
        include_engine=not defer_engine_for_appimage,
        target=args.target,
    )

    if not (DESKTOP / "node_modules").is_dir():
        run([npm_executable(), "ci"], cwd=DESKTOP)
    if not args.skip_checks:
        run([npm_executable(), "run", "check"], cwd=DESKTOP)
        run([npm_executable(), "test"], cwd=DESKTOP)

    command = [
        npm_executable(),
        "run",
        "tauri",
        "--",
        "build",
        "--verbose",
        "--ci",
        "--config",
        str(CONFIG_PATH),
    ]
    if args.debug:
        command.append("--debug")
    if args.target:
        command.extend(["--target", args.target])
    if args.bundles:
        command.extend(["--bundles", args.bundles])
    if args.no_bundle:
        command.append("--no-bundle")
    environment = tauri_build_environment()
    if defer_engine_for_appimage:
        # linuxdeploy runs only on the desktop host when engine/ is staged afterward;
        # keep ENGINE_DIR out of LD_LIBRARY_PATH so host libs resolve from the distro.
        existing_ld = os.environ.get("LD_LIBRARY_PATH")
        if existing_ld:
            environment["LD_LIBRARY_PATH"] = existing_ld
        else:
            environment.pop("LD_LIBRARY_PATH", None)
    cargo_target = Path(environment.get("CARGO_TARGET_DIR", DESKTOP / "src-tauri/target"))
    if args.target:
        cargo_target = cargo_target / args.target
    # Keep compiled dependencies, but never select installers left by a previous
    # backend or release from the shared Cargo output directory.
    bundles = cargo_target / ("debug" if args.debug else "release") / "bundle"
    if bundles.exists():
        shutil.rmtree(bundles)
    linuxdeploy_symlinks: list[Path] = []
    linuxdeploy_backup = None
    try:
        # Inside the try: a failed wrapper setup must still remove the links already made.
        if includes_appimage and not defer_engine_for_appimage:
            linuxdeploy_symlinks = _symlink_engine_libs_for_linuxdeploy()
        if includes_appimage:
            linuxdeploy_backup = _wrap_linuxdeploy_for_appimage()
        run(command, cwd=DESKTOP, env=environment)
        if includes_appimage:
            pinned_runtime = ensure_pinned_appimage_runtime(appimage_arch(args.target))
            _repack_linux_appimages_with_system_mksquashfs(
                bundles,
                target=args.target,
                runtime_path=pinned_runtime,
                engine_dir=ENGINE_DIR,
            )
        if includes_deb:
            _prune_linux_deb_packages(bundles)
    finally:
        _restore_linuxdeploy_wrapper(linuxdeploy_backup)
        removed_linuxdeploy_symlinks = False
        for link in linuxdeploy_symlinks:
            try:
                link.unlink()
                removed_linuxdeploy_symlinks = True
            except OSError:
                result = subprocess.run(["sudo", "rm", "-f", str(link)], capture_output=True)
                removed_linuxdeploy_symlinks = (
                    removed_linuxdeploy_symlinks or result.returncode == 0
                )
        if removed_linuxdeploy_symlinks:
            subprocess.run(["sudo", "ldconfig"], capture_output=True)
    # A release must not carry the developer diagnostics: scan the window build, the
    # engine and the host binary every build produces, locally and in CI alike.
    scanner = [sys.executable, str(ROOT / "scripts" / "check_release_has_no_devdiag.py")]
    host_name = "localsr-next.exe" if windows_host() else "localsr-next"
    run([*scanner, "window", str(DESKTOP / "dist")])
    run([*scanner, "engine", str(ENGINE_DIR)])
    run([*scanner, "host", str(cargo_target / ("debug" if args.debug else "release") / host_name)])
    if sys.platform == "darwin" and not args.private_preview_media:
        mac_app = bundles / "macos" / "LocalSR.app"
        if mac_app.is_dir():
            run(
                [
                    sys.executable,
                    str(ROOT / "scripts" / "verify_shipped_binaries.py"),
                    str(mac_app),
                    "--platform",
                    "macos",
                    "--check-notices",
                    "--output",
                    str(BUILD_ROOT / "shipped-binaries.json"),
                ]
            )
    print(
        f"LocalSR built for {platform.system()} {platform.machine()}. "
        "This build uses the Tauri desktop and the separate Python inference worker.",
        flush=True,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
