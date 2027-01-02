#!/usr/bin/env python3
"""Update from older releases with their own code, before a release ships.

The 0.5.2 incident (docs/postmortems/2026-11-23-updates-from-0.5.0.md): every 0.5.0
install refused the in-app update to 0.5.2, because the feed named an engine manifest
0.5.0 cannot read, and a Windows CUDA host since 0.5.2 ignores the engine 0.5.0 installs.
No test had run an older release's update code. This check does:

1. Package this release's engine for one edition as a release does, and sign the files and
   a feed entry with a disposable key (nothing here is published).
2. For every older release (--from): check out its tag, build its update code with a probe
   test injected (scripts/upgrade_check/old_release_probe.rs) and run it on those files:
   the contract check, the signed release statement and the engine package installation.
   For chunk-capable releases (0.7.0 and later), also seed an installed copy of that release's
   engine and run its delta updater (scripts/upgrade_check/delta_release_probe.rs) over a
   local HTTP 206 server, verifying chunk reuse and signed file verification.
3. This release's host must then record the engine that updater installed and start it
   (a real handshake), as it does at its first start after such an update: it checks the
   engine against the signed file list the feed names, which the old updater ignores.

Example (macOS, from the engine of a built app):

    python scripts/upgrade_check.py --target macos-arm64-mps --version 0.6.0-beta \\
        --engine path/to/LocalSR.app/Contents/Resources/engine
"""

from __future__ import annotations

import argparse
import collections
import contextlib
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Iterator, Mapping
from pathlib import Path

from beta_update_signing import RELEASE_HOST, _sha256, _sign_statement
from disposable_signing import SigningKey
from prepare_engine_payload import prepare_for_target
from release_targets import (
    UPDATE_ARCH,
    engine_id,
    expected_update_identity,
    protocol_version,
    target,
    target_tier,
    update_files,
    version,
)

ROOT = Path(__file__).resolve().parents[1]
PROBE = Path(__file__).resolve().parent / "upgrade_check" / "old_release_probe.rs"
DELTA_PROBE = Path(__file__).resolve().parent / "upgrade_check" / "delta_release_probe.rs"
# Releases whose updaters are in use and share the probe's API. Add each new release.
OLDER_RELEASES = (
    "v0.4.0-beta",
    "v0.5.0-beta",
    "v0.5.2-beta",
    "v0.6.0-beta",
    "v0.6.1-beta",
    "v0.6.2-beta",
    "v0.6.3-beta",
    "v0.6.4-beta",
    "v0.7.0-beta",
    "v0.7.1-beta",
    "v0.7.2-beta",
    "v0.7.3-beta",
    "v0.7.4-beta",
    "v0.8.0-beta",
    "v0.8.1-beta",
    "v0.8.2-beta",
    "v0.8.3-beta",
    "v0.8.4-beta",
    "v0.8.5-beta",
)
# Representative updater / feed-schema / delta-chunk boundary releases across OLDER_RELEASES.
# Every distinct non-test `(updates, engine_chunks, chunk, engine_files, engine_payload,
# engine_manager, update_storage, app_archive_engine, macos_bundle_installer, verified_dir,
# free_space, disk_room, regular_file, downloads)` epoch in OLDER_RELEASES is represented here
# (enforced by tests/test_tauri_release_tools.py), keeping Tier A CPU/MPS upgrade checks bounded
# at O(epochs) instead of O(releases) while `--all-older-releases` (or
# `LOCALSR_ALL_OLDER_RELEASES=1`) sweeps all tags.
UPDATER_EPOCH_RELEASES = (
    "v0.4.0-beta",
    "v0.5.0-beta",
    "v0.5.2-beta",
    "v0.6.0-beta",
    "v0.6.2-beta",
    "v0.6.4-beta",
    "v0.7.0-beta",
    "v0.7.4-beta",
    "v0.8.0-beta",
    "v0.8.1-beta",
    "v0.8.3-beta",
)
# Multi-GB GPU backends whose full + delta checks run on (oldest_eligible, newest_eligible)
# so CI and release builds stay well inside GitHub's runner wall-time and scratch-disk limits.
HEAVY_GPU_UPDATE_BACKENDS = ("cuda", "rocm", "xpu", "cuda12")
# Maximum number of chunk-capable predecessor tags probed when an optional B-tier target
# was not published in its selected upper-bound release (keeps missing-seed fallback O(1)).
MAX_BTIER_DELTA_FALLBACK_PROBES = 3
# CUDA downloads (Windows and Linux) of releases before v0.7.0-beta were withdrawn from
# GitHub Releases because they contained NVIDIA profiling libraries that may not be
# redistributed. Releases from v0.7.0-beta onward carry clean CUDA assets.
CUDA_MIN_RELEASE = "v0.7.0-beta"
# The Intel Mac (x86_64 CPU, Labs) edition shipped for the first time in v0.8.0-beta;
# earlier tags have no darwin-x86_64-cpu-native assets or Intel update identity.
INTEL_MAC_MIN_RELEASE = "v0.8.0-beta"
NEW_HOST_TEST = (
    "updates::tests::"
    "upgrade_check_the_new_host_records_and_starts_the_engine_an_older_updater_installed"
)


def _run(command: list[str], *, cwd: Path | None = None, env: dict | None = None) -> str:
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
    output = result.stdout + result.stderr
    if result.returncode:
        raise RuntimeError(
            f"{' '.join(command[:4])} failed ({result.returncode}):\n{output[-6000:]}"
        )
    return output


def _current_host_os_arch() -> tuple[str, str]:
    host_os = {"darwin": "macos", "win32": "windows", "linux": "linux"}.get(
        sys.platform, sys.platform
    )
    raw_arch = platform.machine().lower()
    host_arch = {
        "arm64": "aarch64",
        "aarch64": "aarch64",
        "amd64": "x86_64",
        "x86_64": "x86_64",
    }.get(raw_arch, raw_arch)
    return host_os, host_arch


def _probe_binary_os_arch(env: Mapping[str, str] | None = None) -> tuple[str, str]:
    raw_target = (
        ((env if env is not None else os.environ).get("CARGO_BUILD_TARGET") or "").strip().lower()
    )
    if raw_target:
        parts = raw_target.split("-")
        raw_arch = parts[0]
        norm_arch = {
            "arm64": "aarch64",
            "aarch64": "aarch64",
            "amd64": "x86_64",
            "x86_64": "x86_64",
        }.get(raw_arch, raw_arch)
        if "darwin" in parts or "macos" in parts:
            return "macos", norm_arch
        if "windows" in parts:
            return "windows", norm_arch
        if "linux" in parts:
            return "linux", norm_arch
    return _current_host_os_arch()


def _link_or_copy(source: Path, dest: Path) -> None:
    try:
        os.link(source, dest)
    except OSError:
        shutil.copyfile(source, dest)


def _clone_or_copy_tree(src: Path, dst: Path) -> None:
    shutil.rmtree(dst, ignore_errors=True)
    if sys.platform == "darwin":
        res = subprocess.run(["cp", "-Rc", str(src), str(dst)], capture_output=True, check=False)
        if res.returncode == 0:
            return
        shutil.rmtree(dst, ignore_errors=True)
    shutil.copytree(src, dst, symlinks=True)


def _find_engine_chunks_binary(cargo_target: Path | None = None) -> Path | None:
    suffix = ".exe" if sys.platform == "win32" else ""
    roots: list[Path] = []
    if cargo_target is not None:
        roots.append(cargo_target)
    if env_dir := os.environ.get("CARGO_TARGET_DIR"):
        roots.append(Path(env_dir))
    roots.append(ROOT / "desktop" / "src-tauri" / "target")
    build_target = (os.environ.get("CARGO_BUILD_TARGET") or "").strip()
    rel_dirs = (
        (
            Path(build_target) / "release",
            Path(build_target) / "debug",
            Path("release"),
            Path("debug"),
        )
        if build_target
        else (Path("release"), Path("debug"))
    )
    for root in roots:
        for rel_dir in rel_dirs:
            candidate = root / rel_dir / f"engine-chunks{suffix}"
            if candidate.is_file():
                return candidate
    return None


def _ensure_engine_chunks_binary(cargo_target: Path) -> Path:
    found = _find_engine_chunks_binary(cargo_target)
    if found is not None:
        return found
    env = os.environ | {"CARGO_TARGET_DIR": str(cargo_target)}
    _run(
        [
            "cargo",
            "build",
            "--manifest-path",
            str(ROOT / "desktop/src-tauri/Cargo.toml"),
            "--release",
            "--features",
            "release-tools",
            "--bin",
            "engine-chunks",
        ],
        env=env,
    )
    found = _find_engine_chunks_binary(cargo_target)
    if found is None:
        raise RuntimeError("engine-chunks binary missing after cargo build")
    return found


def candidate_feed(
    target_id: str,
    release_version: str,
    work: Path,
    key: SigningKey,
    *,
    engine: Path | None,
    payload: Path | None,
    as_in_052: bool = False,
    app_archive: Path | None = None,
    ensure_chunks: bool = False,
    cargo_target: Path | None = None,
    candidate_engine_id: str | None = None,
) -> tuple[Path, Path, dict]:
    """The candidate's engine package and a signed feed entry for it, as a release has them.

    Returns the feed, the folder of the files the old updater reads, and the contract.
    """
    entry = target(target_id)
    commit = _run(["git", "rev-parse", "HEAD"], cwd=ROOT).strip()
    files = update_files(entry, release_version)
    folder = work / "candidate"
    shutil.rmtree(folder, ignore_errors=True)
    folder.mkdir(parents=True)
    if payload is not None:
        # Links to the release's files in a folder of its own: the disposable signatures
        # must never land beside, or replace, the release's real ones.
        listed = json.loads(payload.read_bytes())["parts"]
        shutil.copyfile(payload, folder / payload.name)  # rewritten below: never a link
        for source in (payload.parent / part["filename"] for part in listed):
            _link_or_copy(source, folder / source.name)
        prepare_for_target(
            target_id,
            folder,
            reuse=folder / payload.name,
            release_version=release_version,
            commit=commit,
            engine_id=candidate_engine_id,
        )
        # Carry adjacent chunk store files (if built) into the candidate folder via hard links
        # so older releases' updaters are also checked against a feed carrying chunks + packs.
        source_chunks = payload.parent / files["engine_chunks"]
        if source_chunks.is_file():
            shutil.copyfile(source_chunks, folder / source_chunks.name)
            pack_prefix = files["engine_chunks_pack_prefix"]
            for source_pack in sorted(payload.parent.glob(f"{pack_prefix}*")):
                if source_pack.name.endswith((".sig", ".sha256")):
                    continue
                _link_or_copy(source_pack, folder / source_pack.name)
    else:
        prepare_for_target(
            target_id,
            folder,
            engine=engine,
            release_version=release_version,
            commit=commit,
            engine_id=candidate_engine_id,
        )
        if ensure_chunks and engine is not None and not (folder / files["engine_chunks"]).is_file():
            binary = _ensure_engine_chunks_binary(cargo_target or (work / "cargo-target"))
            stem = files["engine_chunks"].removesuffix(".engine-chunks.json.zst")
            _run(
                [
                    str(binary),
                    "build",
                    "--engine-dir",
                    str(engine),
                    "--engine-files",
                    str(folder / files["engine_files"]),
                    "--out-dir",
                    str(folder),
                    "--stem",
                    stem,
                ]
            )
    manifest = json.loads((folder / files["engine_manifest"]).read_bytes())
    update = folder / files["engine_update_manifest"]
    parts = [folder / part["filename"] for part in manifest["parts"]]
    host = RELEASE_HOST.format(version=release_version)

    def download(path: Path) -> dict:
        key.sign_file(path)
        digest, size = _sha256([path])
        signature = path.with_name(path.name + ".sig").read_text(encoding="utf-8")
        return {
            "name": path.name,
            "url": f"{host}/{path.name}",
            "size": size,
            "sha256": digest,
            "signature": signature,
        }

    app_unpacked_extra = 0
    if app_archive is not None:
        package = folder / app_archive.name
        _link_or_copy(app_archive, package)
        source_app_chunks = app_archive.parent / files["app_chunks"]
        if source_app_chunks.is_file():
            shutil.copyfile(source_app_chunks, folder / source_app_chunks.name)
            app_pack_prefix = files["app_chunks_pack_prefix"]
            for source_pack in sorted(app_archive.parent.glob(f"{app_pack_prefix}*")):
                if source_pack.name.endswith((".sig", ".sha256")):
                    continue
                _link_or_copy(source_pack, folder / source_pack.name)
        with tarfile.open(app_archive) as archive:
            app_unpacked_extra = sum(member.size for member in archive.getmembers())
    else:
        package = work / files["update_package"]
        package.write_bytes(b"stands in for the application package")
    package_digest, package_size = _sha256([package])
    manifest_engine_id = manifest.get("engine_id") or engine_id(entry, commit)
    engine_block: dict = {
        "id": manifest_engine_id,
        # --as-in-0.5.2 names the full manifest, as the 0.5.2 feed did: the check must fail.
        "manifest": download(folder / files["engine_manifest"] if as_in_052 else update),
        "parts": [download(part) for part in parts],
        # Named as a release names it; older updaters must ignore the field.
        "files": download(folder / files["engine_files"]),
    }
    candidate_chunks = folder / files["engine_chunks"]
    if candidate_chunks.is_file():
        pack_prefix = files["engine_chunks_pack_prefix"]
        pack_paths = sorted(
            path
            for path in folder.iterdir()
            if path.name.startswith(pack_prefix) and not path.name.endswith((".sig", ".sha256"))
        )
        if pack_paths:
            engine_block["chunks"] = download(candidate_chunks)
            engine_block["packs"] = [
                {"name": pack.name, "url": f"{host}/{pack.name}"} for pack in pack_paths
            ]
    contract: dict = {
        "channel": "beta" if "-" in release_version else "stable",
        "backend": entry["update"]["backend"],
        "kind": entry["update"]["kind"],
        "protocol": protocol_version(),
        "engine_id": manifest_engine_id,
        "size": package_size,
        "unpacked_size": (app_unpacked_extra or package_size) + 2 * manifest["unpacked_bytes"],
        "sha256": package_digest,
        "engine": engine_block,
    }
    if "app_chunks" in files:
        candidate_app_chunks = folder / files["app_chunks"]
        if candidate_app_chunks.is_file():
            app_pack_prefix = files["app_chunks_pack_prefix"]
            app_pack_paths = sorted(
                path
                for path in folder.iterdir()
                if path.name.startswith(app_pack_prefix)
                and not path.name.endswith((".sig", ".sha256"))
            )
            if app_pack_paths:
                contract["app_chunks"] = download(candidate_app_chunks)
                contract["app_packs"] = [
                    {"name": pack.name, "url": f"{host}/{pack.name}"} for pack in app_pack_paths
                ]
    feed_key = expected_update_identity(entry, commit)["target"]
    statements = work / "statements"
    statements.mkdir(exist_ok=True)
    _sign_statement(contract, release_version, feed_key, statements, key.sign_file)
    feed = work / "feed.json"
    feed.write_text(
        json.dumps(
            {
                "version": release_version,
                "platforms": {
                    feed_key: {
                        "url": f"{host}/{package.name}",
                        "signature": key.signature(package.read_bytes(), package.name),
                        "localsr": contract,
                    }
                },
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return feed, folder, contract | {"feed_key": feed_key}


def _checkout(tag: str, destination: Path) -> None:
    if subprocess.run(
        ["git", "rev-parse", "-q", "--verify", f"refs/tags/{tag}"], cwd=ROOT, capture_output=True
    ).returncode:
        _run(["git", "fetch", "--depth", "1", "origin", "tag", tag, "--no-tags"], cwd=ROOT)
    shutil.rmtree(destination, ignore_errors=True)
    destination.mkdir(parents=True, exist_ok=True)
    proc = subprocess.Popen(
        ["git", "archive", "--format=tar", tag],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    assert proc.stdout is not None
    try:
        with tarfile.open(fileobj=proc.stdout, mode="r|") as archive:
            archive.extractall(destination, filter="tar")
    finally:
        proc.stdout.close()
    stderr = proc.stderr.read().decode("utf-8", errors="replace") if proc.stderr else ""
    if proc.wait() != 0:
        raise RuntimeError(f"git archive {tag} failed: {stderr[-2000:]}")


def _inject_probe(source: Path, probe_file: Path) -> None:
    crate = source / "desktop" / "src-tauri"
    shutil.copyfile(probe_file, crate / "src" / "upgrade_probe.rs")
    with (crate / "src" / "updates.rs").open("a", encoding="utf-8") as updates:
        updates.write('\n#[cfg(test)]\n#[path = "upgrade_probe.rs"]\nmod upgrade_probe;\n')
    # The app's build script embeds the frontend; the probe does not need a real one.
    dist = source / "desktop" / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text("<!doctype html><title>probe</title>\n")


def _probe_cache_path(
    probe_cache: Path,
    tag: str,
    kind: str,
    probe_file: Path,
    *,
    env: Mapping[str, str] | None = None,
) -> Path:
    probe_os, probe_arch = _probe_binary_os_arch(env)
    probe_hash = hashlib.sha256(probe_file.read_bytes()).hexdigest()[:12]
    suffix = ".exe" if probe_os == "windows" else ""
    safe_tag = re.sub(r"[^A-Za-z0-9._-]", "_", tag)
    return probe_cache / f"{safe_tag}-{kind}-{probe_os}-{probe_arch}-{probe_hash}{suffix}"


def _extract_test_executable(cargo_json_output: str) -> Path:
    executable: Path | None = None
    for line in cargo_json_output.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        if message.get("reason") != "compiler-artifact":
            continue
        target_info = message.get("target") or {}
        profile = message.get("profile") or {}
        exe = message.get("executable")
        if (
            isinstance(exe, str)
            and exe
            and profile.get("test") is True
            and "lib" in (target_info.get("kind") or [])
        ):
            executable = Path(exe)
    if executable is None:
        raise RuntimeError("cargo test --no-run did not report a library test executable")
    return executable


def _unique_work_subdir(work: Path, prefix: str) -> Path:
    safe_prefix = re.sub(r"[^A-Za-z0-9._-]", "_", prefix)
    return work / f"{safe_prefix}-{os.getpid()}-{uuid.uuid4().hex[:12]}"


def _ensure_probe_binary(
    tag: str,
    kind: str,
    probe_file: Path,
    work: Path,
    cargo_target: Path,
    probe_cache: Path,
    *,
    prune_cargo_target: bool = False,
) -> Path:
    env = os.environ | {"CARGO_TARGET_DIR": str(cargo_target)}
    if prune_cargo_target:
        env["CARGO_INCREMENTAL"] = "0"
    probe_os, probe_arch = _probe_binary_os_arch(env)
    cached = _probe_cache_path(probe_cache, tag, kind, probe_file, env=env)
    with _probe_cache_lock(probe_cache):
        if cached.is_file():
            return cached
    source = _unique_work_subdir(work, f"source-{tag}")
    _checkout(tag, source)
    try:
        crate = source / "desktop" / "src-tauri"
        _inject_probe(source, probe_file)
        build_output = _run(
            [
                "cargo",
                "test",
                "--manifest-path",
                str(crate / "Cargo.toml"),
                "--lib",
                "--no-run",
                "--message-format=json",
            ],
            env=env,
        )
        built = _extract_test_executable(build_output)
        cached.parent.mkdir(parents=True, exist_ok=True)
        staged = cached.with_name(f".{cached.name}.{os.getpid()}.{uuid.uuid4().hex[:12]}.tmp")
        try:
            shutil.copyfile(built, staged)
            shutil.copymode(built, staged)
            parts_hash = hashlib.sha256(PROBE.read_bytes()).hexdigest()[:12]
            delta_hash = hashlib.sha256(DELTA_PROBE.read_bytes()).hexdigest()[:12]
            with _probe_cache_lock(cached.parent):
                if cached.is_file():
                    _safe_unlink(staged)
                else:
                    os.replace(staged, cached)
                leased_names = _active_leased_probe_names(
                    cached.parent, probe_os, probe_arch, parts_hash, delta_hash
                )
                if leased_names is not None:
                    safe_tag = re.sub(r"[^A-Za-z0-9._-]", "_", tag)
                    sibling_re = re.compile(
                        rf"^{re.escape(safe_tag)}-{re.escape(kind)}-"
                        rf"{re.escape(probe_os)}-{re.escape(probe_arch)}-[0-9a-f]{{12}}(?:\.exe)?$"
                    )
                    for sibling in cached.parent.iterdir():
                        if (
                            sibling != cached
                            and sibling_re.fullmatch(sibling.name) is not None
                            and sibling.name not in leased_names
                            and sibling.is_file()
                        ):
                            _safe_unlink(sibling)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        return cached
    finally:
        shutil.rmtree(source, ignore_errors=True)


_LOCAL_PROBE_CACHE_LOCK = threading.Lock()


@contextlib.contextmanager
def _probe_cache_lock(probe_cache: Path) -> Iterator[None]:
    """Serialize probe-cache lease updates, cache lookups/publishes, and pruning across processes."""
    probe_cache.mkdir(parents=True, exist_ok=True)
    lock_path = probe_cache / ".probe-cache.lock"
    with _LOCAL_PROBE_CACHE_LOCK:
        fd = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o666)
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                deadline = time.monotonic() + 120.0
                while True:
                    try:
                        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        if time.monotonic() >= deadline:
                            raise
                        time.sleep(0.02)
                try:
                    yield
                finally:
                    os.lseek(fd, 0, os.SEEK_SET)
                    try:
                        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
                    except OSError:
                        pass
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX)
                try:
                    yield
                finally:
                    fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)


_LOCAL_PROBE_LEASE_COUNTS: dict[Path, collections.Counter[str]] = {}
_LOCAL_PROBE_EXTERNAL_LEASES: dict[Path, set[str]] = {}


def _read_lease_lines(path: Path) -> tuple[bool, list[str]]:
    """Return `(exists, lines)` without `Path.is_file()` (which suppresses `PermissionError` in 3.14+)."""
    try:
        return True, path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return False, []


@contextlib.contextmanager
def _probe_lease_reservation(
    probe_cache: Path | None,
    probe_os: str,
    probe_arch: str,
    names: set[str],
) -> Iterator[None]:
    """Reference-counted, fail-closed lease reservation shared by `main()` and `_leased_probe_binary`."""
    if probe_cache is None or not names:
        yield
        return
    lease_path = _probe_lease_path(probe_cache, probe_os, probe_arch)
    lease_key = Path(os.path.realpath(lease_path))
    with _probe_cache_lock(probe_cache):
        existed_on_disk, raw_lines = _read_lease_lines(lease_path)
        on_disk = {line.strip() for line in raw_lines if line.strip()}
        in_proc_before = _LOCAL_PROBE_LEASE_COUNTS.get(lease_key, collections.Counter())
        active_before = {item for item, cnt in in_proc_before.items() if cnt > 0}
        ext_after = set(_LOCAL_PROBE_EXTERNAL_LEASES.get(lease_key, set())) | (
            names & (on_disk - active_before)
        )
        in_proc_after = collections.Counter(in_proc_before)
        for name in names:
            in_proc_after[name] += 1
        active_after = on_disk | {item for item, cnt in in_proc_after.items() if cnt > 0}
        if active_after != on_disk or not existed_on_disk:
            _write_probe_lease(lease_path, active_after)
        _LOCAL_PROBE_LEASE_COUNTS[lease_key] = in_proc_after
        if ext_after:
            _LOCAL_PROBE_EXTERNAL_LEASES[lease_key] = ext_after
    try:
        yield
    finally:
        with _probe_cache_lock(probe_cache):
            counts = _LOCAL_PROBE_LEASE_COUNTS.get(lease_key)
            if counts is not None:
                for name in names:
                    if counts[name] > 1:
                        counts[name] -= 1
                    else:
                        counts.pop(name, None)
                still_active = {item for item, cnt in counts.items() if cnt > 0}
                if not still_active:
                    _LOCAL_PROBE_LEASE_COUNTS.pop(lease_key, None)
                ext_set = _LOCAL_PROBE_EXTERNAL_LEASES.get(lease_key, set())
                ended_local = names - still_active
                droppable = ended_local - ext_set
                if ext_set:
                    ext_set.difference_update(ended_local)
                    if not ext_set:
                        _LOCAL_PROBE_EXTERNAL_LEASES.pop(lease_key, None)
                try:
                    existed_now, now_lines = _read_lease_lines(lease_path)
                    disk_now = {line.strip() for line in now_lines if line.strip()}
                    remaining = (disk_now - droppable) | still_active
                    if remaining:
                        if remaining != disk_now or not existed_now:
                            _write_probe_lease(lease_path, remaining)
                    elif existed_now:
                        _safe_unlink(lease_path)
                except (OSError, UnicodeDecodeError):
                    # Fail closed: keep the existing lease file intact rather than
                    # risking removal of other active reservations held by this PID.
                    pass


@contextlib.contextmanager
def _leased_probe_binary(
    tag: str,
    kind: str,
    probe_file: Path,
    work: Path,
    cargo_target: Path,
    probe_cache: Path,
    *,
    prune_cargo_target: bool = False,
) -> Iterator[Path]:
    """Acquire an atomic locked probe-cache lease covering lookup, build, and execution."""
    probe_os, probe_arch = _probe_binary_os_arch(os.environ)
    expected = _probe_cache_path(probe_cache, tag, kind, probe_file, env=os.environ)
    with _probe_lease_reservation(probe_cache, probe_os, probe_arch, {expected.name}):
        yield _ensure_probe_binary(
            tag,
            kind,
            probe_file,
            work,
            cargo_target,
            probe_cache,
            prune_cargo_target=prune_cargo_target,
        )


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.GetExitCodeProcess.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_uint32),
        ]
        kernel32.GetExitCodeProcess.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        # PROCESS_QUERY_LIMITED_INFORMATION = 0x1000, STILL_ACTIVE = 259,
        # ERROR_INVALID_PARAMETER = 87 (definitive nonexistent PID on Windows).
        handle = kernel32.OpenProcess(0x1000, 0, pid)
        if not handle:
            return ctypes.get_last_error() != 87
        try:
            code = ctypes.c_uint32(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == 259
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def _safe_unlink(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except PermissionError:
        # Windows denies unlinking an executable currently mapped by a concurrent check.
        pass


def _sweep_dead_pid_work_subdirs(parent: Path, prefix: str) -> None:
    pattern = re.compile(rf"^{re.escape(prefix)}-(\d+)-[0-9a-f]{{12}}$")
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    for entry in entries:
        match = pattern.match(entry.name)
        if match is None:
            continue
        if not _is_pid_alive(int(match.group(1))):
            shutil.rmtree(entry, ignore_errors=True)


@contextlib.contextmanager
def _shared_release_work_lock(base_work: Path):
    """Prevent standalone `--work` trees inside `$OUT` from racing macOS release scripts."""
    if os.name == "nt":
        yield
        return
    resolved_work = base_work.resolve()
    resolved_lock_out = (
        Path(lock_out).resolve()
        if (lock_out := os.environ.get("LOCALSR_RELEASE_LOCK_OUT"))
        else None
    )

    def _has_lock_file(directory: Path) -> bool:
        try:
            return (directory / ".release.lock").is_file()
        except PermissionError:
            return False

    matched_parents: list[Path] = []
    if _has_lock_file(resolved_work):
        matched_parents.append(resolved_work)
    for candidate in (resolved_work, *resolved_work.parents):
        parent = candidate.parent
        if parent == candidate:
            break
        if _has_lock_file(parent) or (
            candidate.name == "upgrade-check" and parent.name.startswith("release-")
        ):
            if parent not in matched_parents:
                matched_parents.append(parent)
    lock_parents = [p for p in reversed(matched_parents) if p != resolved_lock_out]
    if not lock_parents:
        yield
        return
    import fcntl

    acquired_fds: list[int] = []
    try:
        for lock_parent in lock_parents:
            lock_parent.mkdir(parents=True, exist_ok=True)
            lock_path = lock_parent / ".release.lock"
            fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                os.close(fd)
                raise RuntimeError(
                    f"Another release build currently owns {lock_parent}; pass a separate --work directory"
                ) from exc
            acquired_fds.append(fd)
        yield
    finally:
        for fd in reversed(acquired_fds):
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


@contextlib.contextmanager
def _shared_cargo_target_lock(target_root: Path | None, *, include_self: bool = True):
    """Coordinate `--cargo-target` builds (including nested paths) with release `debug/` cleanup."""
    if os.name == "nt" or target_root is None:
        yield
        return
    resolved_target = target_root.resolve()
    matched_dirs: list[Path] = []
    for candidate in (resolved_target, *resolved_target.parents):
        if (
            (include_self and candidate == resolved_target)
            or candidate.name.startswith("upgrade-check-target")
            or (candidate / ".cargo-target.lock").is_file()
        ):
            if candidate not in matched_dirs:
                matched_dirs.append(candidate)
    if not matched_dirs:
        yield
        return
    import fcntl

    acquired_fds: list[int] = []
    try:
        for lock_dir in reversed(matched_dirs):
            lock_dir.mkdir(parents=True, exist_ok=True)
            fd = os.open(str(lock_dir / ".cargo-target.lock"), os.O_CREAT | os.O_RDWR, 0o644)
            try:
                fcntl.flock(fd, fcntl.LOCK_SH)
            except BaseException:
                os.close(fd)
                raise
            acquired_fds.append(fd)
        yield
    finally:
        for fd in reversed(acquired_fds):
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            finally:
                os.close(fd)


def _probe_lease_path(probe_cache: Path, host_os: str, host_arch: str) -> Path:
    return probe_cache / f".active-check-{host_os}-{host_arch}-{os.getpid()}.lease"


def _probe_names_for_tags(
    tags: set[str] | tuple[str, ...],
    host_os: str,
    host_arch: str,
    parts_hash: str,
    delta_hash: str,
) -> set[str]:
    return {
        f"{re.sub(r'[^A-Za-z0-9._-]', '_', tag)}-{kind}-{host_os}-{host_arch}-{kind_hash}{ext}"
        for tag in tags
        for kind, kind_hash in (("parts", parts_hash), ("delta", delta_hash))
        for ext in ("", ".exe")
    }


def _write_probe_lease(lease_file: Path, entries: set[str]) -> None:
    staged = lease_file.with_name(f"{lease_file.name}.tmp")
    payload = "\n".join(sorted(entries)) + ("\n" if entries else "")
    try:
        staged.write_text(payload, encoding="utf-8")
        os.replace(staged, lease_file)
    except BaseException:
        _safe_unlink(staged)
        raise


def _active_leased_probe_names(
    probe_cache: Path,
    host_os: str,
    host_arch: str,
    parts_hash: str,
    delta_hash: str,
) -> set[str] | None:
    lease_re = re.compile(
        rf"^\.active-check-{re.escape(host_os)}-{re.escape(host_arch)}-([0-9]+)\.lease(\.tmp)?$"
    )
    leased_names: set[str] = set()
    leased_tags: set[str] = set()
    try:
        entries = list(probe_cache.iterdir())
    except OSError:
        return None
    for entry in entries:
        lease_match = lease_re.fullmatch(entry.name)
        if lease_match is None:
            continue
        pid = int(lease_match.group(1))
        is_tmp = lease_match.group(2) is not None
        if not _is_pid_alive(pid):
            _safe_unlink(entry)
            continue
        if is_tmp:
            continue
        try:
            existed_entry, lines = _read_lease_lines(entry)
        except (OSError, UnicodeDecodeError):
            return None
        if not existed_entry:
            continue
        for raw in lines:
            item = raw.strip()
            if not item:
                continue
            if f"-{host_os}-{host_arch}-" in item:
                leased_names.add(item)
            else:
                leased_tags.add(item)
    if leased_tags:
        leased_names.update(
            _probe_names_for_tags(leased_tags, host_os, host_arch, parts_hash, delta_hash)
        )
    return leased_names


def _prune_unselected_probes(
    probe_cache: Path | None,
    keep_tags: tuple[str, ...],
    *,
    target_id: str | None = None,
) -> None:
    """Trim cached older-release probe binaries for tags outside `keep_tags`.

    Prefix cache restores carry binaries from earlier release trains; pruning unselected
    tag prefixes keeps uploaded GitHub Actions probe caches bounded at O(selected_tags)
    without ever deleting unrelated non-probe files, another architecture's probes, or
    binaries leased by a concurrent `upgrade_check.py` process sharing `probe_cache`.
    """
    if probe_cache is None or not probe_cache.is_dir():
        return
    if target_id is not None:
        entry = target(target_id)
        host_os, host_arch = entry["platform"], UPDATE_ARCH[entry["architecture"]]
    else:
        host_os, host_arch = _probe_binary_os_arch()
    probe_re = re.compile(
        rf"^v[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9._-]*-(?:parts|delta)-"
        rf"{re.escape(host_os)}-{re.escape(host_arch)}-[0-9a-f]{{12}}(?:\.exe)?$"
    )
    staged_re = re.compile(
        rf"^\.v[0-9]+\.[0-9]+\.[0-9]+[A-Za-z0-9._-]*-(?:parts|delta)-"
        rf"{re.escape(host_os)}-{re.escape(host_arch)}-[0-9a-f]{{12}}(?:\.exe)?\.([0-9]+)(?:\.[0-9a-f]{{12}})?\.tmp$"
    )
    parts_hash = hashlib.sha256(PROBE.read_bytes()).hexdigest()[:12]
    delta_hash = hashlib.sha256(DELTA_PROBE.read_bytes()).hexdigest()[:12]
    base_keep = _probe_names_for_tags(keep_tags, host_os, host_arch, parts_hash, delta_hash)
    with _probe_cache_lock(probe_cache):
        leased_names = _active_leased_probe_names(
            probe_cache, host_os, host_arch, parts_hash, delta_hash
        )
        allowed_names = (base_keep | leased_names) if leased_names is not None else None
        for entry in probe_cache.iterdir():
            if not entry.is_file():
                continue
            staged_match = staged_re.fullmatch(entry.name)
            if staged_match is not None:
                pid = int(staged_match.group(1))
                if not _is_pid_alive(pid):
                    _safe_unlink(entry)
                continue
            if (
                allowed_names is not None
                and probe_re.fullmatch(entry.name) is not None
                and entry.name not in allowed_names
            ):
                _safe_unlink(entry)


def _prune_old_cargo_target(cargo_target: Path) -> None:
    """Remove per-tag debug artifacts from `cargo_target` between tags so disk usage stays bounded.

    Leaves `cargo_target/release` (where `engine-chunks` may have been built) intact.
    """
    shutil.rmtree(cargo_target / "debug", ignore_errors=True)
    if cargo_target.is_dir():
        for child in cargo_target.iterdir():
            if child.is_dir() and child.name not in {"debug", "release"}:
                shutil.rmtree(child / "debug", ignore_errors=True)


def check_from(
    tag: str,
    feed: Path,
    files: Path,
    contract: dict,
    key: SigningKey,
    work: Path,
    cargo_target: Path,
    *,
    run_new_host: bool = True,
    probe_cache: Path | None = None,
    prune_cargo_target: bool = False,
) -> list[str]:
    """Update from release `tag` with its own code; returns the problems found."""
    profile = _unique_work_subdir(work, f"from-{tag}")
    try:
        shutil.rmtree(profile, ignore_errors=True)
        next_root = profile / "LocalSR" / "next"
        next_root.mkdir(parents=True)
        env = os.environ | {
            "CARGO_TARGET_DIR": str(cargo_target),
            "LSR_PROBE_FEED": str(feed),
            "LSR_PROBE_KEY": contract["feed_key"],
            "LSR_PROBE_PUBLIC_KEY": key.public_key,
            "LSR_PROBE_INSTALLED": tag.removeprefix("v"),
            "LSR_PROBE_NEXT_ROOT": str(next_root),
            "LSR_PROBE_FILES": str(files),
        }
        if prune_cargo_target:
            env["CARGO_INCREMENTAL"] = "0"
        if probe_cache is not None:
            try:
                with _leased_probe_binary(
                    tag,
                    "parts",
                    PROBE,
                    work,
                    cargo_target,
                    probe_cache,
                    prune_cargo_target=prune_cargo_target,
                ) as binary:
                    output = _run(
                        [str(binary), "upgrade_probe", "--nocapture", "--test-threads", "1"],
                        env=env,
                    )
            except RuntimeError as error:
                failed = [line for line in str(error).splitlines() if "PROBE FAILED" in line]
                return [f"{tag}'s updater: {failed[0] if failed else str(error)[-2000:]}"]
            if "LSR_PROBE_WORKER=" not in output:
                return [f"{tag}'s updater: the probe did not run (no LSR_PROBE_WORKER line)"]
        else:
            source = _unique_work_subdir(work, f"source-{tag}")
            _checkout(tag, source)
            try:
                crate = source / "desktop" / "src-tauri"
                _inject_probe(source, PROBE)
                try:
                    output = _run(
                        [
                            "cargo",
                            "test",
                            "--manifest-path",
                            str(crate / "Cargo.toml"),
                            "--lib",
                            "upgrade_probe",
                            "--",
                            "--nocapture",
                            "--test-threads",
                            "1",
                        ],
                        env=env,
                    )
                except RuntimeError as error:
                    failed = [line for line in str(error).splitlines() if "PROBE FAILED" in line]
                    return [f"{tag}'s updater: {failed[0] if failed else str(error)[-2000:]}"]
                if "LSR_PROBE_WORKER=" not in output:
                    return [f"{tag}'s updater: the probe did not run (no LSR_PROBE_WORKER line)"]
            finally:
                shutil.rmtree(source, ignore_errors=True)
        if not run_new_host:
            return []
        # This release's host, at its first start after that update.
        try:
            output = _run(
                [
                    "cargo",
                    "test",
                    "--manifest-path",
                    str(ROOT / "desktop/src-tauri/Cargo.toml"),
                    "--lib",
                    "--",
                    "--ignored",
                    "--exact",
                    NEW_HOST_TEST,
                    "--nocapture",
                ],
                env=os.environ
                | {
                    "LSR_PROBE_ROOT": str(profile),
                    "LSR_PROBE_ENGINE_ID": contract["engine_id"],
                    "LSR_PROBE_BACKEND": contract["backend"],
                    # The new host fetches the engine's signed file list from the feed's files.
                    "LSR_PROBE_FEED": str(feed),
                    "LSR_PROBE_KEY": contract["feed_key"],
                    "LSR_PROBE_PUBLIC_KEY": key.public_key,
                    "LSR_PROBE_FILES": str(files),
                },
            )
        except RuntimeError as error:
            failed = [line for line in str(error).splitlines() if "PROBE FAILED" in line]
            return [f"new host after {tag}'s update: {failed[0] if failed else str(error)[-2000:]}"]
        if "LSR_PROBE_HOST=" not in output:
            return [f"new host after {tag}'s update: the check did not run"]
        return []
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def seed_delta_install(
    profile: Path,
    tag: str,
    entry: dict,
    key: SigningKey,
    *,
    seed_engine: Path,
    seed_files: Path | None = None,
    seed_app: Path | None = None,
) -> tuple[Path, str, Path | None]:
    """Seed `profile/LocalSR/next` with an installed engine as `tag`'s updater/installer leaves it.

    Returns `(next_root, old_engine_id, copied_app_bundle)`.
    """
    next_root = profile / "LocalSR" / "next"
    shutil.rmtree(profile, ignore_errors=True)
    next_root.mkdir(parents=True)
    parsed_files: dict | None = None
    if seed_files is not None:
        raw_bytes = seed_files.read_bytes()
        parsed_files = json.loads(raw_bytes)
        old_engine_id = str(parsed_files["engine_id"])
    else:
        raw_bytes = b""
        old_engine_id = f"{entry['id']}-installed-{tag.removeprefix('v').replace('.', '_')}"
    old_root = next_root / "engines" / old_engine_id
    old_root.mkdir(parents=True)
    _clone_or_copy_tree(seed_engine, old_root / "engine")
    (next_root / "active-engine.txt").write_text(old_engine_id, encoding="utf-8")
    if parsed_files is not None and seed_files is not None:
        stored_list = {
            "document": raw_bytes.decode("utf-8"),
            "signature": key.signature(raw_bytes, seed_files.name),
        }
        (old_root / "engine-files.signed.json").write_text(
            json.dumps(stored_list), encoding="utf-8"
        )
        meta = {
            "id": old_engine_id,
            "backend": entry["update"]["backend"],
            "os": parsed_files["os"],
            "arch": parsed_files["arch"],
            "protocol_version": parsed_files["protocol_version"],
            "handshake_passed": True,
            "verified_install": True,
            "version": parsed_files["version"],
            "files": parsed_files["files"],
        }
        (old_root / "meta.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    copied_app: Path | None = None
    if seed_app is not None:
        copied_app = profile / seed_app.name
        _clone_or_copy_tree(seed_app, copied_app)
    return next_root, old_engine_id, copied_app


class _HttpMultiStream(io.RawIOBase):
    """Stream multiple sequential HTTP URLs as one contiguous readable stream."""

    def __init__(self, urls: list[tuple[str, str]], timeout: int = 120) -> None:
        super().__init__()
        self._urls = iter(urls)
        self._timeout = timeout
        self._current: urllib.request.addinfourl | None = None
        self._hasher = hashlib.sha256()
        self._expected_sha: str | None = None

    def readable(self) -> bool:
        return True

    def _close_current(self) -> None:
        if self._current is not None:
            self._current.close()
            if self._expected_sha is not None and self._hasher.hexdigest() != self._expected_sha:
                raise ValueError("Downloaded release part failed SHA-256 verification")
            self._current = None

    def readinto(self, buffer: bytearray | memoryview) -> int:
        mv = memoryview(buffer).cast("B")
        while True:
            if self._current is None:
                try:
                    url, expected_sha = next(self._urls)
                except StopIteration:
                    return 0
                self._hasher = hashlib.sha256()
                self._expected_sha = expected_sha
                req = urllib.request.Request(url, headers={"User-Agent": "localsr-upgrade-check"})
                self._current = urllib.request.urlopen(req, timeout=self._timeout)
            n = self._current.readinto(mv)
            if n:
                self._hasher.update(mv[:n])
                return n
            self._close_current()

    def close(self) -> None:
        try:
            self._close_current()
        finally:
            super().close()


def _fetch_file(url: str, dest: Path) -> Path:
    dest.parent.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "localsr-upgrade-check"})
    with urllib.request.urlopen(req, timeout=120) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 1024)
    return dest


def fetch_release_seed(
    tag: str,
    target_id: str,
    dest: Path,
    *,
    include_app: bool = False,
) -> tuple[Path, Path, Path | None]:
    """Download and unpack `tag`'s published engine (and optional macOS `.app`) into `dest`."""
    unavailable = _target_unavailable_in_release(tag, target_id)
    if unavailable is not None:
        raise ValueError(f"{tag} ({target_id}): {unavailable}")
    entry = target(target_id)
    rel_version = tag.removeprefix("v")
    files = update_files(entry, rel_version)
    host = RELEASE_HOST.format(version=rel_version)
    shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True)

    manifest_path = _fetch_file(
        f"{host}/{files['engine_manifest']}", dest / files["engine_manifest"]
    )
    files_path = _fetch_file(f"{host}/{files['engine_files']}", dest / files["engine_files"])
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    engine_dir = dest / "engine"
    engine_dir.mkdir(parents=True)
    part_urls = [(f"{host}/{part['filename']}", part["sha256"]) for part in manifest["parts"]]
    with _HttpMultiStream(part_urls) as raw_stream:
        with tarfile.open(fileobj=raw_stream, mode="r|gz") as tar:
            tar.extractall(engine_dir, filter="data")

    app_bundle: Path | None = None
    if include_app and entry["platform"] == "macos":
        app_root = dest / "app"
        app_root.mkdir(parents=True)
        app_url = f"{host}/{files['update_package']}"
        req = urllib.request.Request(app_url, headers={"User-Agent": "localsr-upgrade-check"})
        with urllib.request.urlopen(req, timeout=180) as resp:
            with tarfile.open(fileobj=resp, mode="r|gz") as tar:
                tar.extractall(app_root, filter="tar")
        bundles = [p for p in app_root.iterdir() if p.name.endswith(".app") and p.is_dir()]
        if len(bundles) != 1:
            raise RuntimeError(f"Expected 1 .app bundle in {app_url}, found {len(bundles)}")
        app_bundle = bundles[0]
    return engine_dir, files_path, app_bundle


def fetch_release_seed_if_present(
    tag: str,
    target_id: str,
    dest: Path,
    *,
    include_app: bool = False,
) -> tuple[Path, Path, Path | None] | None:
    """Like `fetch_release_seed`, returning None only if the initial B-tier manifest is absent (404).

    Once a B-tier target's initial engine manifest is downloaded into `dest`, any 404 on its
    `engine_files`, engine parts, or macOS `.app.tar.gz` propagates immediately instead of
    silently falling back to an older release and concealing an incomplete publication.
    """
    entry = target(target_id)
    manifest_name = update_files(entry, tag.removeprefix("v"))["engine_manifest"]
    try:
        return fetch_release_seed(tag, target_id, dest, include_app=include_app)
    except urllib.error.HTTPError as error:
        if error.code == 404 and target_tier(entry) == "B" and not (dest / manifest_name).is_file():
            shutil.rmtree(dest, ignore_errors=True)
            return None
        raise


def check_delta_from(
    tag: str,
    target_id: str,
    feed: Path,
    files: Path,
    contract: dict,
    key: SigningKey,
    work: Path,
    cargo_target: Path,
    *,
    seed_engine: Path,
    seed_files: Path | None = None,
    seed_app: Path | None = None,
    test_engine_delta: bool = False,
    probe_cache: Path | None = None,
    prune_cargo_target: bool = False,
) -> tuple[list[str], dict | None]:
    """Run `tag`'s delta updater against `feed` from a seeded install; return `(problems, metrics)`."""
    entry = target(target_id)
    profile = _unique_work_subdir(work, f"delta-from-{tag}")
    try:
        next_root, old_engine_id, copied_app = seed_delta_install(
            profile,
            tag,
            entry,
            key,
            seed_engine=seed_engine,
            seed_files=seed_files,
            seed_app=seed_app,
        )
        env = os.environ | {
            "CARGO_TARGET_DIR": str(cargo_target),
            "LSR_PROBE_FEED": str(feed),
            "LSR_PROBE_KEY": contract["feed_key"],
            "LSR_PROBE_PUBLIC_KEY": key.public_key,
            "LSR_PROBE_INSTALLED": tag.removeprefix("v"),
            "LSR_PROBE_OLD_ENGINE_ID": old_engine_id,
            "LSR_PROBE_NEXT_ROOT": str(next_root),
            "LSR_PROBE_FILES": str(files),
            "LSR_PROBE_TARGET_OS": entry["platform"],
            "LSR_PROBE_TARGET_ARCH": UPDATE_ARCH[entry["architecture"]],
        }
        if prune_cargo_target:
            env["CARGO_INCREMENTAL"] = "0"
        if copied_app is not None:
            env["LSR_PROBE_APP_BUNDLE"] = str(copied_app)
        if test_engine_delta:
            env["LSR_PROBE_TEST_ENGINE_DELTA"] = "1"
        metrics: dict | None = None
        if probe_cache is not None:
            try:
                with _leased_probe_binary(
                    tag,
                    "delta",
                    DELTA_PROBE,
                    work,
                    cargo_target,
                    probe_cache,
                    prune_cargo_target=prune_cargo_target,
                ) as binary:
                    output = _run(
                        [
                            str(binary),
                            "upgrade_delta_probe",
                            "--nocapture",
                            "--test-threads",
                            "1",
                        ],
                        env=env,
                    )
            except RuntimeError as error:
                failed = [line for line in str(error).splitlines() if "PROBE FAILED" in line]
                return [
                    f"{tag}'s delta updater: {failed[0] if failed else str(error)[-2000:]}"
                ], None
            marker = "LSR_DELTA_PROBE_RESULT="
            lines = [line for line in output.splitlines() if marker in line]
            if not lines:
                return [f"{tag}'s delta updater: missing {marker} output"], None
            metrics = json.loads(lines[-1].split(marker, 1)[1])
        else:
            source = _unique_work_subdir(work, f"source-{tag}")
            _checkout(tag, source)
            try:
                crate = source / "desktop" / "src-tauri"
                _inject_probe(source, DELTA_PROBE)
                try:
                    output = _run(
                        [
                            "cargo",
                            "test",
                            "--manifest-path",
                            str(crate / "Cargo.toml"),
                            "--lib",
                            "upgrade_delta_probe",
                            "--",
                            "--nocapture",
                            "--test-threads",
                            "1",
                        ],
                        env=env,
                    )
                except RuntimeError as error:
                    failed = [line for line in str(error).splitlines() if "PROBE FAILED" in line]
                    return [
                        f"{tag}'s delta updater: {failed[0] if failed else str(error)[-2000:]}"
                    ], None
                marker = "LSR_DELTA_PROBE_RESULT="
                lines = [line for line in output.splitlines() if marker in line]
                if not lines:
                    return [f"{tag}'s delta updater: missing {marker} output"], None
                metrics = json.loads(lines[-1].split(marker, 1)[1])
            finally:
                shutil.rmtree(source, ignore_errors=True)
        problems: list[str] = []
        for section_key in ("engine_delta", "app_delta"):
            section = metrics.get(section_key)
            if not isinstance(section, dict):
                continue
            if section.get("full_archive_requests", 1) != 0:
                problems.append(f"{tag} {section_key}: downloaded full archive")
            if section.get("bytes_downloaded", 0) >= section.get("full_archive_size", 0):
                problems.append(
                    f"{tag} {section_key}: downloaded {section.get('bytes_downloaded')} >= full {section.get('full_archive_size')}"
                )
            if section.get("chunks_reused", 0) <= 0:
                problems.append(f"{tag} {section_key}: reused 0 chunks")
            if section.get("verified") is not True:
                problems.append(f"{tag} {section_key}: result did not verify")
        if "engine_delta" not in metrics and "app_delta" not in metrics:
            problems.append(f"{tag}'s delta updater: neither engine_delta nor app_delta ran")
        return problems, metrics
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def _older(tag: str, candidate: str) -> bool:
    """Whether release `tag` is older than `candidate` (a beta sorts before its release)."""

    def key(text: str) -> tuple:
        core, _, pre = text.removeprefix("v").partition("-")
        return (*(int(part) for part in core.split(".")), 0 if pre else 1, pre)

    return key(tag) < key(candidate)


def _has_chunks(tag: str) -> bool:
    return not _older(tag, "0.7.0-beta")


def _is_cuda_target(target_id: str) -> bool:
    return target(target_id)["update"]["backend"] == "cuda"


def _is_intel_mac_target(target_id: str) -> bool:
    entry = target(target_id)
    return entry["platform"] == "macos" and entry["architecture"] == "x86_64"


def _cuda_assets_withdrawn(tag: str, target_id: str) -> bool:
    return _is_cuda_target(target_id) and _older(tag, CUDA_MIN_RELEASE)


def _target_unavailable_in_release(tag: str, target_id: str) -> str | None:
    if _cuda_assets_withdrawn(tag, target_id):
        return f"CUDA assets withdrawn before {CUDA_MIN_RELEASE}"
    if _is_intel_mac_target(target_id) and _older(tag, INTEL_MAC_MIN_RELEASE):
        return f"Intel Mac edition introduced in {INTEL_MAC_MIN_RELEASE}"
    return None


def older_releases_for(
    target_id: str, releases: tuple[str, ...] | list[str] = OLDER_RELEASES
) -> tuple[str, ...]:
    """Older releases to check for `target_id` (excludes pre-0.7 CUDA and pre-0.8 Intel Mac)."""
    return tuple(tag for tag in releases if _target_unavailable_in_release(tag, target_id) is None)


def bounded_releases_for(
    target_id: str,
    releases: tuple[str, ...] | list[str] = OLDER_RELEASES,
    *,
    candidate_version: str | None = None,
) -> tuple[str, ...]:
    """Bounded default older-release subset for `target_id` (#333).

    Filters `releases` to tags strictly older than `candidate_version` (when provided) before
    selecting endpoints so rebuilds or historical `--version` runs never drop their upper bound:
    - Multi-GB GPU backends (`cuda`, `rocm`, `xpu`, `cuda12`) and Intel Mac (`macos-x86_64-cpu`,
      which runs on slow hosted `macos-15-intel` and locally under Rosetta): check the oldest
      eligible release boundary and the newest eligible release `(eligible[0], eligible[-1])`.
    - Tier A CPU, Apple Silicon MPS, and DirectML targets: check every distinct updater/chunk
      epoch boundary (`UPDATER_EPOCH_RELEASES`) plus the oldest eligible release and the two
      most recent eligible releases (`eligible[-2:]`).
    """
    if candidate_version is not None:
        releases = tuple(tag for tag in releases if _older(tag, candidate_version))
    eligible = older_releases_for(target_id, releases)
    if len(eligible) <= 2:
        return eligible
    entry = target(target_id)
    if entry.get("engine_target"):
        entry = target(entry["engine_target"])
    if entry["update"]["backend"] in HEAVY_GPU_UPDATE_BACKENDS or _is_intel_mac_target(target_id):
        return (eligible[0], eligible[-1])
    keep = {eligible[0], *UPDATER_EPOCH_RELEASES, *eligible[-2:]}
    return tuple(tag for tag in eligible if tag in keep)


def selected_releases_for(
    target_id: str,
    releases: tuple[str, ...] | list[str] = OLDER_RELEASES,
    *,
    candidate_version: str | None = None,
    all_older_releases: bool | None = None,
) -> tuple[str, ...]:
    """Older releases selected for `target_id` under `--all-older-releases` / `LOCALSR_ALL_OLDER_RELEASES`."""
    if all_older_releases is None:
        all_older_releases = os.environ.get("LOCALSR_ALL_OLDER_RELEASES") == "1"
    if all_older_releases:
        if candidate_version is not None:
            releases = tuple(tag for tag in releases if _older(tag, candidate_version))
        return older_releases_for(target_id, releases)
    return bounded_releases_for(target_id, releases, candidate_version=candidate_version)


def _format_delta_summary(metrics: dict) -> list[str]:
    lines: list[str] = []
    for key, label in (("engine_delta", "engine delta"), ("app_delta", "macOS app delta")):
        sec = metrics.get(key)
        if not isinstance(sec, dict):
            continue
        dl = sec["bytes_downloaded"]
        full = sec["full_archive_size"]
        saved_pct = (1.0 - dl / full) * 100.0 if full else 0.0
        lines.append(
            f"     {label}: downloaded {dl:,} B vs full {full:,} B "
            f"({saved_pct:.1f}% smaller; meta {sec['meta_bytes']:,} B + "
            f"ranges {sec['pack_range_bytes']:,} B), "
            f"chunks reused {sec['chunks_reused']}/{sec['chunks_total']} "
            f"(fetched {sec['chunks_fetched']} in {sec['range_requests']} range reqs across "
            f"{sec['packs_fetched']} pack(s)), full_reqs={sec['full_archive_requests']}, "
            f"verified={sec['verified']}, handshake={sec['handshake']}"
        )
    return lines


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--target", required=True, help="Release target, e.g. windows-x86_64-cuda")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--engine", type=Path, help="Frozen engine directory to package")
    source.add_argument(
        "--payload",
        type=Path,
        help="An engine-payload.json with its parts beside it, or their folder (CI)",
    )
    parser.add_argument("--version", help="Version of the candidate (default: pyproject)")
    parser.add_argument("--from", dest="tags", action="append", help="Older release tag")
    parser.add_argument(
        "--work",
        type=Path,
        default=None,
        help="Scratch workspace directory (default: unique per-run subdirectory under build/upgrade-check)",
    )
    parser.add_argument("--cargo-target", type=Path, help="Target folder for the old builds")
    parser.add_argument(
        "--probe-cache",
        type=Path,
        help="Cache directory for compiled older-release probe binaries",
    )
    parser.add_argument(
        "--as-in-0.5.2",
        dest="as_in_052",
        action="store_true",
        help="Build the feed as 0.5.2 did (the incident); the check must then fail",
    )
    parser.add_argument(
        "--delta-seed-engine",
        type=Path,
        help="Installed older release engine directory to seed delta update checks",
    )
    parser.add_argument(
        "--delta-seed-files",
        type=Path,
        help="Signed engine-files.json belonging to --delta-seed-engine",
    )
    parser.add_argument(
        "--delta-seed-app",
        type=Path,
        help="Installed older macOS .app bundle to seed macOS app-chunks delta checks",
    )
    parser.add_argument(
        "--app-archive",
        type=Path,
        help="Candidate .app.tar.gz (and adjacent .app-chunks.*) for macOS app-delta checks",
    )
    parser.add_argument(
        "--fetch-delta-seed",
        action="store_true",
        help="Fetch the older release's published assets when --delta-seed-engine is omitted",
    )
    parser.add_argument(
        "--test-engine-delta",
        action="store_true",
        help="Also exercise EngineSource::DeltaChunks on macOS alongside app_chunks",
    )
    parser.add_argument(
        "--skip-parts-check",
        action="store_true",
        help="Skip the empty-next_root full-parts compatibility check",
    )
    parser.add_argument(
        "--no-delta",
        action="store_true",
        help="Skip delta update checks even for chunk-capable older releases",
    )
    parser.add_argument(
        "--candidate-engine-id",
        help="Override candidate engine_id (for synthetic candidate runs)",
    )
    parser.add_argument(
        "--prune-cargo-target",
        action="store_true",
        help="Prune old-host debug build artifacts from --cargo-target between tags",
    )
    parser.add_argument(
        "--all-older-releases",
        action="store_true",
        default=os.environ.get("LOCALSR_ALL_OLDER_RELEASES") == "1",
        help="Check every eligible release in OLDER_RELEASES (also via LOCALSR_ALL_OLDER_RELEASES=1)",
    )
    parser.add_argument(
        "--btier-delta-fallback",
        action="store_true",
        help="Enable bounded B-tier predecessor delta-seed fallback even with explicit --from",
    )
    args = parser.parse_args()
    release_version = args.version or version()
    base_work = (args.work or (ROOT / "build" / "upgrade-check")).resolve()
    target_lock_root = (args.cargo_target or (base_work / "cargo-target")).resolve()
    include_self_target_lock = args.cargo_target is not None and not args.prune_cargo_target
    with (
        _shared_release_work_lock(base_work),
        _shared_cargo_target_lock(target_lock_root, include_self=include_self_target_lock),
    ):
        base_work.mkdir(parents=True, exist_ok=True)
        _sweep_dead_pid_work_subdirs(base_work, "run")
        work = _unique_work_subdir(base_work, "run")
        work.mkdir(parents=True, exist_ok=True)
        probe_cargo_cleanup: Path | None = None
        try:
            if args.cargo_target is not None:
                requested_cargo_target = args.cargo_target.resolve()
                engine_chunks_cargo_target = requested_cargo_target
                if args.prune_cargo_target:
                    requested_cargo_target.mkdir(parents=True, exist_ok=True)
                    _sweep_dead_pid_work_subdirs(requested_cargo_target, "run-target")
                    cargo_target = _unique_work_subdir(requested_cargo_target, "run-target")
                    probe_cargo_cleanup = cargo_target
                    cargo_target.mkdir(parents=True, exist_ok=True)
                else:
                    cargo_target = requested_cargo_target
            elif args.prune_cargo_target:
                cargo_target = (work / "cargo-target").resolve()
                engine_chunks_cargo_target = cargo_target
            else:
                cargo_target = (base_work / "cargo-target").resolve()
                engine_chunks_cargo_target = cargo_target
            probe_cache = args.probe_cache.resolve() if args.probe_cache else None
            if args.payload is not None and args.payload.is_dir():
                names = update_files(target(args.target), release_version)
                args.payload = args.payload / names["engine_manifest"]
            entry = target(args.target)
            host_os, host_arch = _current_host_os_arch()
            native_host = (entry["platform"], UPDATE_ARCH[entry["architecture"]]) == (
                host_os,
                host_arch,
            )

            bounded_default = not args.tags and not args.all_older_releases
            selected_tags = (
                selected_releases_for(
                    args.target,
                    candidate_version=release_version,
                    all_older_releases=args.all_older_releases,
                )
                if not args.tags
                else ()
            )
            selected_set = set(selected_tags)
            used_probe_tags: set[str] = set(selected_tags)
            allow_btier_fallback = (
                bounded_default or bool(args.btier_delta_fallback)
            ) and not args.all_older_releases
            fallback_excluded_tags: set[str] = (
                set(bounded_releases_for(args.target, candidate_version=release_version))
                | set(args.tags or ())
                if allow_btier_fallback
                else set(selected_set)
            )
            probe_os, probe_arch = _probe_binary_os_arch()
            problems: list[str] = []
            with contextlib.ExitStack() as lease_stack:
                if probe_cache is not None:
                    probe_cache.mkdir(parents=True, exist_ok=True)
                    base_lease_tags = tuple(args.tags) if args.tags else selected_tags
                    leased_tags = set(base_lease_tags)
                    if allow_btier_fallback and base_lease_tags and target_tier(entry) == "B":
                        for candidate_tag in base_lease_tags:
                            leased_tags.update(
                                [
                                    prev
                                    for prev in older_releases_for(args.target)
                                    if _older(prev, candidate_tag)
                                    and _older(prev, release_version)
                                    and _has_chunks(prev)
                                    and prev not in fallback_excluded_tags
                                ][-MAX_BTIER_DELTA_FALLBACK_PROBES:]
                            )
                    parts_hash = hashlib.sha256(PROBE.read_bytes()).hexdigest()[:12]
                    delta_hash = hashlib.sha256(DELTA_PROBE.read_bytes()).hexdigest()[:12]
                    leased_names = _probe_names_for_tags(
                        leased_tags, probe_os, probe_arch, parts_hash, delta_hash
                    )
                    lease_stack.enter_context(
                        _probe_lease_reservation(probe_cache, probe_os, probe_arch, leased_names)
                    )

                if bounded_default and selected_tags:
                    # Prune stale/unselected probes from any restored prefix cache upfront before
                    # candidate_feed() or compilation so early failures/timeouts never re-upload an
                    # unbounded legacy cache in CI `if: always()` steps.
                    upfront_keep = set(selected_tags)
                    if allow_btier_fallback and target_tier(entry) == "B":
                        upfront_keep.update(
                            [
                                prev
                                for prev in older_releases_for(args.target)
                                if _older(prev, selected_tags[-1])
                                and _older(prev, release_version)
                                and _has_chunks(prev)
                                and prev not in fallback_excluded_tags
                            ][-MAX_BTIER_DELTA_FALLBACK_PROBES:]
                        )
                    _prune_unselected_probes(probe_cache, tuple(sorted(upfront_keep)))

                key = SigningKey()
                feed, files, contract = candidate_feed(
                    args.target,
                    release_version,
                    work,
                    key,
                    engine=args.engine,
                    payload=args.payload,
                    as_in_052=args.as_in_052,
                    app_archive=args.app_archive,
                    ensure_chunks=not args.no_delta,
                    cargo_target=engine_chunks_cargo_target,
                    candidate_engine_id=args.candidate_engine_id,
                )

                for tag in args.tags or OLDER_RELEASES:
                    if not _older(tag, release_version):
                        print(f"skip update {tag} -> {release_version}: not an older release")
                        continue
                    skip_reason = _target_unavailable_in_release(tag, args.target)
                    if skip_reason is not None:
                        print(
                            f"update {tag} -> {release_version} ({args.target}): skipped: {skip_reason}"
                        )
                        continue
                    if bounded_default and tag not in selected_set:
                        print(
                            f"update {tag} -> {release_version} ({args.target}): skipped: "
                            f"covered by updater epoch and endpoint checks "
                            f"(pass --all-older-releases for full sweep)"
                        )
                        continue
                    try:
                        if args.skip_parts_check:
                            pass
                        elif not native_host:
                            message = (
                                f"skip update {tag} -> {release_version} ({args.target}): "
                                f"cross-os host ({host_os}/{host_arch}); parts probe requires native host"
                            )
                            print(message)
                            # CI always runs each target on its own OS: a skip there means the host
                            # detection broke, and the older-release check would silently vanish.
                            if os.environ.get("CI"):
                                problems.append(message)
                        else:
                            found = check_from(
                                tag,
                                feed,
                                files,
                                contract,
                                key,
                                work,
                                cargo_target,
                                run_new_host=native_host,
                                probe_cache=probe_cache,
                                prune_cargo_target=args.prune_cargo_target,
                            )
                            print(
                                f"{'FAIL' if found else 'ok  '} update {tag} -> {release_version} ({args.target})"
                            )
                            for problem in found:
                                print(f"     {problem}")
                            problems += found
                        if (
                            _has_chunks(tag)
                            and not args.no_delta
                            and not args.as_in_052
                            and (args.delta_seed_engine is not None or args.fetch_delta_seed)
                        ):
                            seed_engine = args.delta_seed_engine
                            seed_files = args.delta_seed_files
                            seed_app = args.delta_seed_app
                            fetched_dir: Path | None = None
                            if seed_engine is None:
                                delta_tag = tag
                                fetched_dir = _unique_work_subdir(work, f"fetched-seed-{delta_tag}")
                                include_app = bool(
                                    args.app_archive and entry["platform"] == "macos"
                                )
                                fetched = fetch_release_seed_if_present(
                                    delta_tag, args.target, fetched_dir, include_app=include_app
                                )
                                if fetched is None and allow_btier_fallback:
                                    # Optional B-tier targets may omit individual releases; probe at most
                                    # MAX_BTIER_DELTA_FALLBACK_PROBES recent chunk-capable predecessors
                                    # (O(1) network work) so bounded mode still exercises delta updates.
                                    shutil.rmtree(fetched_dir, ignore_errors=True)
                                    older_candidates = [
                                        prev
                                        for prev in older_releases_for(args.target)
                                        if _older(prev, tag)
                                        and _older(prev, release_version)
                                        and _has_chunks(prev)
                                        and prev not in fallback_excluded_tags
                                    ][-MAX_BTIER_DELTA_FALLBACK_PROBES:]
                                    for prev in reversed(older_candidates):
                                        fetched_dir = _unique_work_subdir(
                                            work, f"fetched-seed-{prev}"
                                        )
                                        fetched = fetch_release_seed_if_present(
                                            prev, args.target, fetched_dir, include_app=include_app
                                        )
                                        if fetched is not None:
                                            print(
                                                f"note delta  {tag} -> {release_version} ({args.target}): "
                                                f"B-tier target not published in {tag}; falling back to {prev}"
                                            )
                                            delta_tag = prev
                                            used_probe_tags.add(prev)
                                            fallback_excluded_tags.add(prev)
                                            break
                                        shutil.rmtree(fetched_dir, ignore_errors=True)
                                if fetched is None:
                                    print(
                                        f"skip delta  {tag} -> {release_version} ({args.target}): "
                                        f"B-tier target was not published in {tag}"
                                    )
                                    continue
                                seed_engine, seed_files, fetched_app = fetched
                                if seed_app is None:
                                    seed_app = fetched_app
                            else:
                                delta_tag = tag
                            try:
                                delta_found, metrics = check_delta_from(
                                    delta_tag,
                                    args.target,
                                    feed,
                                    files,
                                    contract,
                                    key,
                                    work,
                                    cargo_target,
                                    seed_engine=seed_engine,
                                    seed_files=seed_files,
                                    seed_app=seed_app,
                                    test_engine_delta=args.test_engine_delta,
                                    probe_cache=probe_cache,
                                    prune_cargo_target=args.prune_cargo_target,
                                )
                            finally:
                                if fetched_dir is not None:
                                    shutil.rmtree(fetched_dir, ignore_errors=True)
                            print(
                                f"{'FAIL' if delta_found else 'ok  '} delta  {delta_tag} -> {release_version} ({args.target})"
                            )
                            if metrics is not None:
                                for line in _format_delta_summary(metrics):
                                    print(line)
                            for problem in delta_found:
                                print(f"     {problem}")
                            problems += delta_found
                    finally:
                        if args.prune_cargo_target:
                            _prune_old_cargo_target(cargo_target)
            if bounded_default and used_probe_tags:
                _prune_unselected_probes(probe_cache, tuple(sorted(used_probe_tags)))
            return 1 if problems else 0
        finally:
            if probe_cargo_cleanup is not None:
                shutil.rmtree(probe_cargo_cleanup, ignore_errors=True)
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
