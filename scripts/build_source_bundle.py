#!/usr/bin/env python3
"""Assemble the corresponding-source and notice bundle published next to a binary.

The bundle is derived from the binary's actual file inventory (a frozen worker,
an unpacked app bundle or an AppImage AppDir), so every license obligation is
checked against what is really shipped:

* LocalSR's own source at the built commit (``git archive``),
* the LGPL media runtime's corresponding source produced by
  ``packaging/ffmpeg/build_lgpl_media.py``,
* the FFmpeg-free OpenCV source/recipe when ``cv2`` is present,
* optional Ubuntu source packages for host libraries in a Linux AppDir,
* license/notice texts from every bundled Python distribution,
* LocalSR's ``LICENSE`` and ``LICENSE-EXCEPTIONS``, ``THIRD_PARTY_NOTICES.md``, the
  codec policy and a SHA-256 manifest.

The script fails closed when a component that needs corresponding source is
present in the inventory but its source was not supplied.
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LICENSE_NAMES = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|AUTHORS|COPYRIGHT)([.\-_].*)?$", re.I)
RAWPY_DIST_INFO = re.compile(r"(?:^|/)rawpy-([^/]+)\.dist-info/")
MEDIA_LIBRARY = re.compile(r"(^|/)(lib)?(avcodec|avformat|avutil|swscale|swresample)[^/]*$")
OPENCV_MARKER = re.compile(r"(^|/)cv2(/|$)")
# Bundled copyleft libraries that need their exact corresponding source. Pass each
# with --extra-source NAME=PATH (an archive or directory).
EXTRA_SOURCE_RULES = {
    "libraw": (
        # A separate library on macOS and Linux; linked into rawpy's extension on Windows.
        re.compile(r"(^|/)libraw(_r)?[.\-][^/]*$|(^|/)rawpy/[^/]*\.pyd$"),
        "LibRaw (LGPL-2.1/CDDL-1.0) bundled by rawpy; use the matching rawpy sdist",
    ),
    "gcc-runtime": (
        # A separate library on macOS and Linux; linked into the OpenBLAS DLL on Windows.
        re.compile(r"(^|/)libquadmath[.\-][^/]*$|(^|/)libopenblas[^/]*gcc_[^/]*\.dll$"),
        "libquadmath (LGPL-2.1) bundled by NumPy's OpenBLAS; use the exact GCC source the "
        "NumPy wheel was built with",
    ),
    "webkitgtk": (
        # The AppImages bundle a pinned upstream WebKitGTK (scripts/build_webkitgtk.sh) instead
        # of Ubuntu's, so no Ubuntu source package corresponds to it.
        re.compile(
            r"(^|/)usr/lib/(libwebkit2gtk-4\.1|libjavascriptcoregtk-4\.1)\.so[^/]*$"
            r"|(^|/)usr/lib/x86_64-linux-gnu/webkit2gtk-4\.1/"
        ),
        "WebKitGTK built from the upstream release pinned in packaging/linux/webkitgtk.json; "
        "use the source/ directory scripts/build_webkitgtk.sh build writes next to it",
    ),
    "nvshmem": (
        # The Linux CUDA engine ships NVSHMEM's host library built from NVIDIA's Apache-2.0
        # source (scripts/build_nvshmem.py) instead of the wheel's EULA binary.
        re.compile(r"(^|/)libnvshmem_host\.so[^/]*$"),
        "NVSHMEM's host library built from the Apache-2.0 release pinned in "
        "packaging/linux/nvshmem.json; use the source/ directory scripts/build_nvshmem.py build "
        "writes next to it",
    ),
    "appimage-runtime": (
        re.compile(r"^AppRun$"),
        "AppImage type2-runtime 20251108 (MIT, including patches/libfuse/mount.c.diff) "
        "used as the ELF runtime prefix of Linux AppImages",
    ),
    "libfuse": (
        re.compile(r"^AppRun$"),
        "libfuse 3.15.0 (LGPL-2.1), statically linked into AppImage type2-runtime 20251108",
    ),
    "squashfuse": (
        re.compile(r"^AppRun$"),
        "squashfuse 0.5.2 (BSD-2-Clause), statically linked into AppImage type2-runtime 20251108",
    ),
}
# The pinned upstream WebKitGTK the AppImages bundle (scripts/build_webkitgtk.sh).
WEBKITGTK_PIN = ROOT / "packaging" / "linux" / "webkitgtk.json"
# The pinned NVSHMEM source release the Linux CUDA engine's libnvshmem_host is built from.
NVSHMEM_PIN = ROOT / "packaging" / "linux" / "nvshmem.json"
# LGPL libraries a Linux package may only carry as the build host's own Ubuntu copies,
# so that the Ubuntu source fetched for them is their exact corresponding source.
# PyTorch's ROCm wheel bundles copies built on AlmaLinux; build_tauri_preview.py swaps
# in the host's, and verify_distribution_copies refuses a package where that did not
# happen.
DISTRIBUTION_ONLY_LIBRARIES = ("libnuma.so.1", "libelf.so.1", "libdw.so.1")
# The ROCm engine also carries copies under other file names (libnuma.so, libelf.so),
# so candidates are matched by name and identified by the soname inside the file.
DISTRIBUTION_ONLY_CANDIDATE = re.compile(r"^lib(numa|elf|dw)([.\-][^/]*)?\.so")
# Shared libraries an AppDir carries from the build host. Tauri's AppImage bundles the
# WebKitGTK/GTK stack with dozens of LGPL dependencies (cairo, pango, gnutls, libsoup,
# GStreamer, ...), so rather than naming a subset, every library Debian packages provided
# gets its source package; libraries no package owns (those inside wheels) are skipped.
HOST_SHARED_LIBRARY = re.compile(r"(^|/)(?:lib|im-)[^/]*\.so(\.[0-9]+)*$")
# Where a Linux AppDir carries the Debian copyright file of every host package it bundles, and
# the common licence texts those files refer to (stage_host_package_notices).
HOST_DOC_ROOT = Path("/usr/share/doc")
HOST_COMMON_LICENCES = Path("/usr/share/common-licenses")
HOST_NOTICE_DIRECTORY = "usr/share/doc"
HOST_LICENCE_DIRECTORY = "usr/share/common-licenses"
REQUIRED_COMMON_LICENCES = ("Apache-2.0", "BSD", "GPL-2", "GPL-3", "LGPL-2", "LGPL-2.1", "LGPL-3")
COMMON_LICENCE_REFERENCE = re.compile(r"/usr/share/common-licenses/([A-Za-z0-9][A-Za-z0-9.+_-]*)")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def inventory(tree: Path) -> list[str]:
    return sorted(
        path.relative_to(tree).as_posix()
        for path in tree.rglob("*")
        if path.is_file() or path.is_symlink()
    )


def needs_media_source(files: list[str]) -> bool:
    return any(MEDIA_LIBRARY.search(name) for name in files)


def needs_opencv_source(files: list[str]) -> bool:
    return any(OPENCV_MARKER.search(name) for name in files)


def host_libraries(files: list[str]) -> list[str]:
    return sorted(
        name for name in files if "/usr/lib/" in f"/{name}" and HOST_SHARED_LIBRARY.search(name)
    )


def host_library_path(soname: str) -> Path | None:
    """The build host's copy of ``soname`` for this architecture, from ``ldconfig -p``."""
    listing = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, check=False).stdout
    for line in listing.splitlines():
        name, _, rest = line.strip().partition(" ")
        if name == soname and "x86-64" in rest and "=> " in rest:
            path = Path(rest.split("=> ", 1)[1].strip())
            if path.is_file():
                return path
    return None


def build_id(path: Path) -> str | None:
    """The ELF file's GNU build ID, which the linker derives from the build's output."""
    try:
        notes = subprocess.run(
            ["readelf", "-n", str(path)], capture_output=True, text=True, check=False
        ).stdout
    except FileNotFoundError:  # no binutils: fall back to comparing bytes only
        return None
    match = re.search(r"Build ID:\s*([0-9a-f]+)", notes)
    return match.group(1) if match else None


def same_build(bundled: Path, host: Path) -> bool:
    """Whether ``bundled`` is the same build as ``host``.

    linuxdeploy rewrites the RPATH of every host library it copies into an AppDir,
    which changes the bytes but not the GNU build ID that identifies the build.
    """
    if sha256(bundled) == sha256(host):
        return True
    ours = build_id(bundled)
    return ours is not None and ours == build_id(host)


def elf_soname(path: Path) -> str | None:
    """The SONAME recorded in an ELF shared library, or None."""
    try:
        dynamic = subprocess.run(
            ["readelf", "-d", str(path)], capture_output=True, text=True, check=False
        ).stdout
    except FileNotFoundError:
        return None
    match = re.search(r"Library soname: \[([^\]]+)\]", dynamic)
    return match.group(1) if match else None


def distribution_library(path: Path) -> str | None:
    """The DISTRIBUTION_ONLY_LIBRARIES soname ``path`` provides, whatever it is called."""
    if path.name in DISTRIBUTION_ONLY_LIBRARIES:
        return path.name
    if not DISTRIBUTION_ONLY_CANDIDATE.match(path.name) or not path.resolve().is_file():
        return None
    soname = elf_soname(path.resolve())
    return soname if soname in DISTRIBUTION_ONLY_LIBRARIES else None


def verify_distribution_copies(files: list[str], tree: Path) -> list[str]:
    """Refuse bundled DISTRIBUTION_ONLY_LIBRARIES that are not the host's Ubuntu builds."""
    checked: list[str] = []
    for name in files:
        soname = distribution_library(tree / name)
        if soname is None:
            continue
        bundled = (tree / name).resolve()
        host = host_library_path(soname)
        if host is None or not bundled.is_file() or not same_build(bundled, host.resolve()):
            raise SystemExit(
                f"{name} is not the build host's Ubuntu copy of {soname}, so the Ubuntu "
                "source in this bundle would not correspond to it; build the package with "
                "build_tauri_preview.py, which swaps in the host's library"
            )
        checked.append(name)
    return checked


def collect_licenses(tree: Path, destination: Path) -> list[str]:
    """Copy license texts from ``*.dist-info`` directories and top-level notices."""
    copied: list[str] = []
    for dist_info in sorted(tree.rglob("*.dist-info")):
        if not dist_info.is_dir():
            continue
        for candidate in sorted(dist_info.rglob("*")):
            if not candidate.is_file():
                continue
            rel_parts = candidate.relative_to(dist_info).parts
            if LICENSE_NAMES.match(candidate.name) or "licenses" in rel_parts:
                target = destination / dist_info.name / candidate.relative_to(dist_info)
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(candidate, target)
                copied.append(target.relative_to(destination).as_posix())
    return copied


def git_archive(commit: str, destination: Path) -> None:
    with destination.open("wb") as handle:
        subprocess.run(
            ["git", "-C", str(ROOT), "archive", "--format=tar.gz", "--prefix=localsr/", commit],
            check=True,
            stdout=handle,
        )


def _safe_cache_component(text: str) -> str:
    return re.sub(r"[^A-Za-z0-9.+~_-]", "_", text)


def _cached_apt_package_files(entry_dir: Path, spec: str) -> list[Path] | None:
    """Return verified files from ``entry_dir`` for ``spec``, or None if missing/corrupt."""
    if not entry_dir.is_dir():
        return None
    source, _, version = spec.partition("=")
    plain = version.split(":", 1)[-1]
    if plain:
        dsc_path = entry_dir / f"{source}_{plain}.dsc"
        if not dsc_path.is_file():
            return None
    else:
        dsc_candidates = sorted(entry_dir.glob("*.dsc"))
        if len(dsc_candidates) != 1:
            return None
        dsc_path = dsc_candidates[0]
    expected = dsc_files(dsc_path.read_text(encoding="utf-8", errors="replace"))
    if not expected:
        return None
    files: list[Path] = [dsc_path]
    for digest, name in expected:
        if Path(name).name != name:
            return None
        candidate = entry_dir / name
        if not candidate.is_file() or sha256(candidate) != digest:
            return None
        files.append(candidate)
    return files


def host_library_packages(libraries: list[str]) -> set[str]:
    """The Ubuntu packages that own bundled host libraries, as ``dpkg -S */<name>`` finds them.

    The same set gets its source packages (``apt_sources``) and its copyright files
    (``stage_host_package_notices``), so the notices and the sources cover the same packages.
    """
    packages: set[str] = set()
    patterns = sorted({f"*/{Path(name).name}" for name in libraries})
    # dpkg reads its file lists once per call, so ask for many names at a time; it exits 1
    # when some name has no owner but still prints the owners it found.
    for start in range(0, len(patterns), 200):
        query = subprocess.run(
            ["dpkg", "-S", *patterns[start : start + 200]],
            capture_output=True,
            text=True,
            check=False,
        )
        packages.update(owning_packages(query.stdout))
    return packages


def _copy_host_notice(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.unlink(missing_ok=True)
    # The copyright file is often a symlink into a -base or -common package's directory.
    shutil.copyfile(source.resolve(), destination)


def stage_host_package_notices(
    tree: Path,
    *,
    doc_root: Path = HOST_DOC_ROOT,
    licence_root: Path = HOST_COMMON_LICENCES,
) -> list[str]:
    """Copy each bundled host package's Debian copyright file into a Linux AppDir.

    Every package ``host_library_packages`` finds for the AppDir's host libraries gets
    ``usr/share/doc/<package>/copyright``; the common licence texts those files point to
    (``/usr/share/common-licenses/<name>``) and ``REQUIRED_COMMON_LICENCES`` go to
    ``usr/share/common-licenses/``, the paths the copyright files name. Fails closed when the
    build host lacks a copyright file or a required licence text. Returns the packages.
    """
    packages = sorted(host_library_packages(host_libraries(inventory(tree))))
    missing = [name for name in packages if not (doc_root / name / "copyright").is_file()]
    if missing:
        raise SystemExit(
            "the build host has no Debian copyright file for these bundled packages: "
            + ", ".join(missing)
        )
    licences: set[str] = set(REQUIRED_COMMON_LICENCES)
    for name in packages:
        source = doc_root / name / "copyright"
        _copy_host_notice(source, tree / HOST_NOTICE_DIRECTORY / name / "copyright")
        text = source.resolve().read_text(encoding="utf-8", errors="replace")
        licences.update(
            match.rstrip(".,;:)'\"") for match in COMMON_LICENCE_REFERENCE.findall(text)
        )
    absent = sorted(
        name for name in REQUIRED_COMMON_LICENCES if not (licence_root / name).is_file()
    )
    if absent:
        raise SystemExit(f"the build host lacks {licence_root}/" + ", ".join(absent))
    for name in sorted(licences):
        source = licence_root / name
        if source.is_file():
            _copy_host_notice(source, tree / HOST_LICENCE_DIRECTORY / name)
    return packages


def missing_host_package_notices(tree: Path, libraries: list[str]) -> list[str]:
    """Notices an AppDir should carry for its host packages but does not."""
    missing = [
        f"{HOST_NOTICE_DIRECTORY}/{name}/copyright"
        for name in sorted(host_library_packages(libraries))
        if not (tree / HOST_NOTICE_DIRECTORY / name / "copyright").is_file()
    ]
    missing += [
        f"{HOST_LICENCE_DIRECTORY}/{name}"
        for name in REQUIRED_COMMON_LICENCES
        if not (tree / HOST_LICENCE_DIRECTORY / name).is_file()
    ]
    return missing


def apt_sources(
    libraries: list[str],
    tree: Path,
    destination: Path,
    cache_dir: Path | None = None,
) -> list[str]:
    """Download Ubuntu source packages for bundled host libraries (Linux only).

    Returns the ``source=version`` specs fetched; files no Debian package owns are ignored.
    When ``cache_dir`` is given, each ``source=version`` package is stored and reused after
    verifying every file against its ``.dsc`` SHA-256 checksums.
    """
    packages = host_library_packages(libraries)
    specs: list[str] = []
    for package in sorted(packages):
        status = subprocess.run(
            ["dpkg", "-s", package], capture_output=True, text=True, check=False
        ).stdout
        spec = source_package_spec(package, status)
        if spec not in specs:
            specs.append(spec)
    destination.mkdir(parents=True, exist_ok=True)
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
    kept_versions: dict[str, set[str]] = {}
    for spec in specs:
        source, _, version = spec.partition("=")
        if cache_dir is None:
            downloaded = subprocess.run(
                ["apt-get", "source", "--download-only", spec], cwd=destination, check=False
            )
            if downloaded.returncode != 0:
                # The runner image can carry a security update the mirror has superseded.
                snapshot_source(source, version, destination)
            continue

        source_key = _safe_cache_component(source)
        version_key = _safe_cache_component(version or "unversioned")
        kept_versions.setdefault(source_key, set()).add(version_key)
        entry_dir = cache_dir / source_key / version_key
        cached_files = _cached_apt_package_files(entry_dir, spec)
        if cached_files is not None:
            for cached in cached_files:
                shutil.copy2(cached, destination / cached.name)
            continue

        entry_dir.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{version_key}.", dir=entry_dir.parent))
        try:
            downloaded = subprocess.run(
                ["apt-get", "source", "--download-only", spec], cwd=staging, check=False
            )
            if downloaded.returncode != 0:
                # The runner image can carry a security update the mirror has superseded.
                snapshot_source(source, version, staging)
            staged_files = sorted(path for path in staging.iterdir() if path.is_file())
            if not staged_files:
                raise SystemExit(f"no source files downloaded for {spec}")
            for staged in staged_files:
                shutil.copy2(staged, destination / staged.name)
            if entry_dir.exists():
                shutil.rmtree(entry_dir)
            staging.rename(entry_dir)
        except BaseException:
            shutil.rmtree(staging, ignore_errors=True)
            raise

    if cache_dir is not None:
        # Drop superseded cached versions of packages touched in this run so CI caches stay small.
        for source_key, versions in kept_versions.items():
            source_dir = cache_dir / source_key
            if not source_dir.is_dir():
                continue
            for sibling in source_dir.iterdir():
                if sibling.name not in versions:
                    shutil.rmtree(sibling, ignore_errors=True)
    return specs


SNAPSHOT_ARCHIVE = "https://snapshot.ubuntu.com/ubuntu"
SNAPSHOT_AGES_DAYS = (7, 14, 30, 60, 120, 240, 400)


def dsc_files(dsc: str) -> list[tuple[str, str]]:
    """(sha256, file name) pairs from a .dsc's Checksums-Sha256 field."""
    files: list[tuple[str, str]] = []
    in_field = False
    for line in dsc.splitlines():
        if line.startswith("Checksums-Sha256:"):
            in_field = True
            continue
        if in_field and line.startswith(" "):
            digest, _size, name = line.split()
            files.append((digest, name))
        elif in_field:
            break
    return files


# snapshot.ubuntu.com answers 503 now and then (it broke the 0.6.1 Linux builds); a 503
# for a .dsc must not count as "not in this snapshot", and one for a source archive must
# not end the build.
SNAPSHOT_RETRY_SECONDS = (10, 30, 60, 120)


def _snapshot_read(url: str, timeout: float) -> bytes | None:
    """The body at url, None when snapshot says it is not there; retries server errors."""
    delays = iter(SNAPSHOT_RETRY_SECONDS)
    while True:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return response.read()
        except urllib.error.HTTPError as error:
            if error.code < 500:
                return None
            failure: Exception = error
        except (urllib.error.URLError, TimeoutError) as error:
            failure = error
        delay = next(delays, None)
        if delay is None:
            raise SystemExit(f"{url} kept failing; last: {failure}")
        print(f"{url}: {failure}; retrying in {delay} s", file=sys.stderr, flush=True)
        time.sleep(delay)


def snapshot_source(source: str, version: str, destination: Path) -> None:
    """Fetch an exact source package version from snapshot.ubuntu.com, verifying digests."""
    plain = version.split(":", 1)[-1]
    prefix = source[:4] if source.startswith("lib") else source[0]
    now = datetime.datetime.now(datetime.UTC)
    for days in SNAPSHOT_AGES_DAYS:
        stamp = (now - datetime.timedelta(days=days)).strftime("%Y%m%dT%H%M%SZ")
        for component in ("main", "universe", "restricted", "multiverse"):
            base = f"{SNAPSHOT_ARCHIVE}/{stamp}/pool/{component}/{prefix}/{source}/"
            dsc = _snapshot_read(f"{base}{source}_{plain}.dsc", timeout=60)
            if dsc is None:
                continue
            (destination / f"{source}_{plain}.dsc").write_bytes(dsc)
            for digest, name in dsc_files(dsc.decode("utf-8", "replace")):
                target = destination / name
                body = _snapshot_read(base + name, timeout=600)
                if body is None:
                    raise SystemExit(f"{base}{name} is listed in its .dsc but missing")
                target.write_bytes(body)
                if sha256(target) != digest:
                    raise SystemExit(f"{name} from {base} does not match its .dsc digest")
            return
    raise SystemExit(f"no source package found for {source}={version}")


# Bundled host libraries come from the system library directories. A file with the same
# name elsewhere (Chrome keeps its own library copies under /opt on GitHub's runners) is
# not ours.
SYSTEM_LIBRARY_DIRECTORIES = ("/lib/", "/lib64/", "/usr/lib/", "/usr/lib64/")


def owning_packages(dpkg_search: str) -> set[str]:
    """Package names from ``dpkg -S`` output for system library paths, ignoring diversions."""
    packages: set[str] = set()
    for line in dpkg_search.splitlines():
        if line.startswith("diversion by ") or ": " not in line:
            continue
        owners, path = line.split(": ", 1)
        if not path.strip().startswith(SYSTEM_LIBRARY_DIRECTORIES):
            continue
        packages.update(owner.strip().split(":")[0] for owner in owners.split(",") if owner.strip())
    return packages


def source_package_spec(package: str, status: str) -> str:
    """Map ``dpkg -s`` output to ``source=version`` for ``apt-get source``."""
    fields = dict(
        line.split(":", 1) for line in status.splitlines() if ":" in line and not line[0].isspace()
    )
    version = fields.get("Version", "").strip()
    source = fields.get("Source", "").strip()
    if source:
        name, _, rest = source.partition(" ")
        if rest.startswith("(") and rest.endswith(")"):
            version = rest[1:-1]
        return f"{name}={version}" if version else name
    return f"{package}={version}" if version else package


def copy_tree(source: Path, destination: Path) -> None:
    if not source.is_dir():
        raise SystemExit(f"required corresponding-source directory is missing: {source}")
    shutil.copytree(source, destination, dirs_exist_ok=True)


def _registered_libraw_archives(rawpy_version: str) -> set[str]:
    """Registered upstream LibRaw archive names for rawpy releases without a PyPI sdist."""
    registry_path = ROOT / "packaging" / "extra-sources.json"
    if not registry_path.is_file():
        return set()
    registry = json.loads(registry_path.read_text(encoding="utf-8"))
    archives: set[str] = set()
    for key, entry in registry.get("sources", {}).items():
        if entry.get("extra_source", key) != "libraw":
            continue
        if entry.get("rawpy_version") == rawpy_version:
            archives.add(entry["url"].rsplit("/", 1)[-1])
    return archives


def _verify_webkitgtk_extra_source(supplied: Path) -> None:
    """The pinned WebKitGTK's source directory must hold exactly what the pin names."""
    pin = json.loads(WEBKITGTK_PIN.read_text(encoding="utf-8"))
    tarball = supplied / f"webkitgtk-{pin['version']}.tar.xz"
    if not tarball.is_file() or sha256(tarball) != pin["sha256"]:
        raise SystemExit(
            f"--extra-source webkitgtk ({supplied}) lacks webkitgtk-{pin['version']}.tar.xz "
            f"with the pinned SHA-256 {pin['sha256']}"
        )
    needed = [Path(patch).name for patch in pin["patches"]]
    needed += ["build_webkitgtk.sh", "webkitgtk.json", "BUILD-INFO.txt"]
    missing = [name for name in needed if not (supplied / name).is_file()]
    if not any((supplied / "licences").glob("*LGPL-2.1*")):
        missing.append("licences/*LGPL-2.1*")
    if missing:
        raise SystemExit(f"--extra-source webkitgtk ({supplied}) lacks {', '.join(missing)}")


def _verify_nvshmem_extra_source(supplied: Path) -> None:
    """The NVSHMEM source directory must hold the pinned tarball, recipe and licence texts."""
    pin = json.loads(NVSHMEM_PIN.read_text(encoding="utf-8"))
    tarball = supplied / f"nvshmem-{pin['tag']}.tar.gz"
    if not tarball.is_file() or sha256(tarball) != pin["sha256"]:
        raise SystemExit(
            f"--extra-source nvshmem ({supplied}) lacks nvshmem-{pin['tag']}.tar.gz "
            f"with the pinned SHA-256 {pin['sha256']}"
        )
    needed = [*pin["notice_files"], "build_nvshmem.py", "nvshmem.json", "BUILD-INFO.txt"]
    missing = [name for name in needed if not (supplied / name).is_file()]
    if missing:
        raise SystemExit(f"--extra-source nvshmem ({supplied}) lacks {', '.join(missing)}")


def _verify_libraw_extra_source(files: list[str], supplied: Path) -> None:
    """Refuse a libraw archive whose version differs from the bundled rawpy dist-info."""
    versions = sorted({m.group(1) for f in files if (m := RAWPY_DIST_INFO.search(f))})
    if not versions:
        return
    if len(versions) > 1:
        raise SystemExit(f"inventory contains multiple rawpy versions: {', '.join(versions)}")
    version = versions[0]
    prefix = f"rawpy-{version}"
    registered = _registered_libraw_archives(version)

    def _matches_name(name: str) -> bool:
        return name == prefix or name.startswith((f"{prefix}.", f"{prefix}-")) or name in registered

    if supplied.is_file():
        matches = _matches_name(supplied.name)
    else:
        matches = _matches_name(supplied.name) or any(
            _matches_name(child.name) for child in supplied.iterdir()
        )
    if not matches:
        raise SystemExit(
            f"--extra-source libraw ({supplied.name}) does not match bundled rawpy {version}"
        )


def build(arguments: argparse.Namespace) -> dict:
    tree = Path(arguments.inventory).resolve()
    output = Path(arguments.output).resolve()
    if not tree.is_dir():
        raise SystemExit(f"inventory directory does not exist: {tree}")
    if output.exists() and any(output.iterdir()):
        raise SystemExit(f"output directory must be empty: {output}")
    output.mkdir(parents=True, exist_ok=True)
    files = inventory(tree)
    report: dict = {"inventory": str(tree), "files": len(files), "components": {}}

    if arguments.commit:
        commit = subprocess.run(
            ["git", "-C", str(ROOT), "rev-parse", "--verify", f"{arguments.commit}^{{commit}}"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        git_archive(commit, output / "localsr-source.tar.gz")
        report["components"]["localsr"] = {"commit": commit}

    if needs_media_source(files):
        if not arguments.media_source:
            raise SystemExit(
                "the inventory contains FFmpeg libraries; pass --media-source with the "
                "corresponding-source directory from build_lgpl_media.py"
            )
        copy_tree(Path(arguments.media_source), output / "media-runtime")
        report["components"]["media-runtime"] = {"source": arguments.media_source}

    if needs_opencv_source(files):
        if not arguments.opencv_source:
            raise SystemExit(
                "the inventory contains OpenCV; pass --opencv-source with its pinned source, "
                "patch and build recipe"
            )
        copy_tree(Path(arguments.opencv_source), output / "opencv")
        report["components"]["opencv"] = {"source": arguments.opencv_source}

    extras = dict(item.split("=", 1) for item in (arguments.extra_source or []))
    for name, (pattern, description) in EXTRA_SOURCE_RULES.items():
        if not any(pattern.search(file) for file in files):
            continue
        if name not in extras:
            raise SystemExit(
                f"the inventory contains {description}; pass --extra-source {name}=PATH"
            )
        supplied = Path(extras[name])
        target = output / "extra-sources" / name
        if supplied.is_dir():
            if name == "libraw":
                _verify_libraw_extra_source(files, supplied)
            if name == "webkitgtk":
                _verify_webkitgtk_extra_source(supplied)
            if name == "nvshmem":
                _verify_nvshmem_extra_source(supplied)
            copy_tree(supplied, target)
        elif supplied.is_file():
            if name in ("webkitgtk", "nvshmem"):
                raise SystemExit(
                    f"--extra-source {name} must be the source/ directory of the pinned build "
                    "(tarball, build script and licence texts), not a single file"
                )
            if name == "libraw":
                _verify_libraw_extra_source(files, supplied)
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(supplied, target / supplied.name)
        else:
            raise SystemExit(f"--extra-source {name} does not exist: {supplied}")
        report["components"][name] = {"source": str(supplied)}

    host = host_libraries(files)
    if host:
        report["components"]["host-libraries"] = host
        if arguments.apt_sources:
            report["components"]["distribution-copies"] = verify_distribution_copies(files, tree)
            if (tree / "AppRun").exists():
                # An AppImage carries each host package's copyright file itself
                # (build_tauri_preview.py stages them with stage_host_package_notices).
                missing_notices = missing_host_package_notices(tree, host)
                if missing_notices:
                    raise SystemExit(
                        "the AppImage lacks the Debian notices of its host packages: "
                        + ", ".join(missing_notices)
                    )
                report["components"]["host-package-notices"] = sorted(
                    path.parent.name for path in (tree / HOST_NOTICE_DIRECTORY).glob("*/copyright")
                )
            apt_cache = getattr(arguments, "apt_source_cache", None)
            report["components"]["ubuntu-source-packages"] = apt_sources(
                host,
                tree,
                output / "ubuntu-sources",
                cache_dir=Path(apt_cache) if apt_cache else None,
            )
        elif not arguments.allow_missing_host_sources:
            raise SystemExit(
                "the inventory bundles host libraries; run on the build host with "
                "--apt-sources to include their Ubuntu source packages"
            )

    licenses = collect_licenses(tree, output / "licenses")
    report["components"]["python-distribution-licenses"] = len(licenses)
    # Native notices that live inside a package rather than its .dist-info (the OpenVINO
    # plugin lists the libraries it bundles there).
    plugin_directories = [path for path in tree.rglob("onnxruntime_ep_openvino") if path.is_dir()]
    notices = sorted(tree.rglob("onnxruntime_ep_openvino/third-party-programs.txt"))
    if plugin_directories and not notices:
        raise SystemExit("the bundled OpenVINO plugin lacks its third-party-programs.txt")
    for notice in notices:
        target = output / "licenses" / "onnxruntime-ep-openvino" / notice.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(notice, target)
        report["components"]["openvino-plugin-notices"] = target.relative_to(output).as_posix()
    ort_directories = [path for path in tree.rglob("onnxruntime") if path.is_dir()]
    ort_notices = sorted(tree.rglob("onnxruntime/ThirdPartyNotices.txt"))
    has_macos_intel_iomp = any(Path(name).name == "libiomp5.dylib" for name in files)
    if has_macos_intel_iomp and ort_directories and not ort_notices:
        raise SystemExit(
            "the bundled macOS x86_64 ONNX Runtime lacks its onnxruntime/ThirdPartyNotices.txt"
        )
    for notice in ort_notices:
        target = output / "licenses" / "onnxruntime" / notice.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(notice, target)
        report["components"]["onnxruntime-notices"] = target.relative_to(output).as_posix()
    if has_macos_intel_iomp:
        notices_text = " ".join(
            (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8", errors="replace").split()
        )
        required = (
            "libiomp5.dylib",
            "1997-2022",
            "Intel End User License Agreement for Developer Tools",
            "7.3",
            "$100",
            "libtorch_cpu.dylib",
            "Intel Simplified Software License",
            "ONNX Runtime 1.23.2",
            "rawpy 0.25.1",
            "0.21.4",
        )
        missing_tokens = [token for token in required if token not in notices_text]
        if missing_tokens:
            raise SystemExit(
                "THIRD_PARTY_NOTICES.md is missing required macOS x86_64 notices: "
                + ", ".join(missing_tokens)
            )
    for name in ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"):
        shutil.copy2(ROOT / name, output / name)
    rust_notices = ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md"
    if rust_notices.is_file():
        shutil.copy2(rust_notices, output / rust_notices.name)
    shutil.copy2(ROOT / "packaging" / "ffmpeg" / "codec-policy.json", output / "codec-policy.json")
    if arguments.environment:
        # The Mac worker is frozen from the release Mac's Python environment rather than
        # from a lock file in the repository; this records the exact package versions.
        shutil.copy2(arguments.environment, output / "build-environment.txt")
        report["components"]["build-environment"] = "build-environment.txt"
    opencv_note = (
        "`opencv/` holds the pinned `opencv-python-headless` source archive (including its bundled\n"
        "`3rdparty/libpng` and `3rdparty/zlib` sources), `opencv-disabled-module-typing.patch`, and\n"
        "`build_macos_face_runtime.py`.\n"
        if "opencv" in report["components"]
        else ""
    )
    webkitgtk_note = (
        "`extra-sources/webkitgtk/` holds the exact WebKitGTK release tarball the AppImage's\n"
        "WebKitGTK was built from, the patches, the build script with its pin\n"
        "(`webkitgtk.json`, including the CMake options), `BUILD-INFO.txt` and the licence texts.\n"
        "To use a modified WebKitGTK, rebuild it with that script, copy the libraries and helper\n"
        "processes into the unpacked AppImage (`--appimage-extract`) and apply the `/usr` to `././`\n"
        "path rewrite, as THIRD_PARTY_NOTICES.md (Linux AppImage WebKitGTK notice) describes.\n"
        if "webkitgtk" in report["components"]
        else ""
    )
    nvshmem_note = (
        "`extra-sources/nvshmem/` holds the NVSHMEM release tarball (NVIDIA's Apache-2.0 source)\n"
        "the Linux CUDA engine's `libnvshmem_host.so.3` was built from, unmodified, with the build\n"
        "script, its pin (`nvshmem.json`, including the CMake options and the CUDA toolkit),\n"
        "`BUILD-INFO.txt` and NVSHMEM's `LICENSE`, `NOTICE` and `License.txt`.\n"
        if "nvshmem" in report["components"]
        else ""
    )
    appimage_runtime_note = (
        "`extra-sources/appimage-runtime/`, `extra-sources/libfuse/` and "
        "`extra-sources/squashfuse/` hold the exact source archives (and libfuse patch) for the\n"
        "pinned AppImage type2-runtime (`packaging/linux/appimage-runtime.json`), which statically\n"
        "links libfuse (LGPL-2.1) and squashfuse (BSD-2-Clause).\n"
        if "libfuse" in report["components"]
        else ""
    )
    (output / "README.md").write_text(
        "# LocalSR corresponding source and notices\n\n"
        "This archive accompanies one LocalSR binary download. LocalSR is free software under\n"
        "the GNU Affero General Public License, version 3 only (`LICENSE`), with the additional\n"
        "terms in `LICENSE-EXCEPTIONS`; the GPU runtimes named there are not part of its\n"
        "Corresponding Source.\n\n"
        "`localsr-source.tar.gz` is LocalSR's source at the commit the binary was built from,\n"
        "with its build and packaging scripts and the lock files that pin its dependencies. The\n"
        "archive also holds the exact sources and build instructions of its LGPL media runtime\n"
        "and other components that require them, and the license texts of bundled components.\n"
        + opencv_note
        + appimage_runtime_note
        + webkitgtk_note
        + nvshmem_note
        + "This software uses libraries from the FFmpeg project under the LGPLv2.1; LocalSR does\n"
        "not own FFmpeg. To relink the media runtime, rebuild it with `media-runtime/README.md`\n"
        "and replace the bundled `libav*`/`libsw*` shared libraries.\n",
        encoding="utf-8",
    )
    manifest = {
        path.relative_to(output).as_posix(): sha256(path)
        for path in sorted(output.rglob("*"))
        if path.is_file()
    }
    report["sha256"] = manifest
    (output / "manifest.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inventory", required=True, help="frozen worker, app bundle or AppDir")
    parser.add_argument("--output", required=True, help="empty output directory")
    # Required: a bundle without LocalSR's own source is not its corresponding source.
    parser.add_argument(
        "--commit", required=True, help="LocalSR commit to archive (for example HEAD)"
    )
    parser.add_argument("--media-source", help="corresponding-source dir from build_lgpl_media")
    parser.add_argument("--opencv-source", help="OpenCV source, patch and recipe directory")
    parser.add_argument(
        "--extra-source",
        action="append",
        metavar="NAME=PATH",
        help=f"corresponding source for: {', '.join(EXTRA_SOURCE_RULES)}",
    )
    parser.add_argument(
        "--apt-sources", action="store_true", help="fetch Ubuntu sources for host libraries"
    )
    parser.add_argument(
        "--apt-source-cache",
        help="cache directory for verified Ubuntu source packages",
    )
    parser.add_argument(
        "--environment", help="the package list of the Python environment the worker was built in"
    )
    parser.add_argument(
        "--allow-missing-host-sources",
        action="store_true",
        help="for local inspection only; never for a published download",
    )
    arguments = parser.parse_args(argv)
    report = build(arguments)
    print(json.dumps({key: value for key, value in report.items() if key != "sha256"}, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
