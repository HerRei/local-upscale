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
import urllib.error
import urllib.request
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
)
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
    for root in roots:
        for profile in ("release", "debug"):
            candidate = root / profile / f"engine-chunks{suffix}"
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


def _probe_cache_path(probe_cache: Path, tag: str, kind: str, probe_file: Path) -> Path:
    host_os, host_arch = _current_host_os_arch()
    probe_hash = hashlib.sha256(probe_file.read_bytes()).hexdigest()[:12]
    suffix = ".exe" if sys.platform == "win32" else ""
    safe_tag = re.sub(r"[^A-Za-z0-9._-]", "_", tag)
    return probe_cache / f"{safe_tag}-{kind}-{host_os}-{host_arch}-{probe_hash}{suffix}"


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
    cached = _probe_cache_path(probe_cache, tag, kind, probe_file)
    if cached.is_file():
        return cached
    env = os.environ | {"CARGO_TARGET_DIR": str(cargo_target)}
    if prune_cargo_target:
        env["CARGO_INCREMENTAL"] = "0"
    source = work / f"source-{tag}"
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
        staged = cached.with_name(f".{cached.name}.{os.getpid()}.tmp")
        try:
            shutil.copy2(built, staged)
            os.replace(staged, cached)
        except BaseException:
            staged.unlink(missing_ok=True)
            raise
        host_os, host_arch = _current_host_os_arch()
        safe_tag = re.sub(r"[^A-Za-z0-9._-]", "_", tag)
        prefix = f"{safe_tag}-{kind}-{host_os}-{host_arch}-"
        for sibling in cached.parent.iterdir():
            if sibling != cached and sibling.name.startswith(prefix) and sibling.is_file():
                sibling.unlink(missing_ok=True)
        return cached
    finally:
        shutil.rmtree(source, ignore_errors=True)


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
    profile = work / f"from-{tag}"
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
                binary = _ensure_probe_binary(
                    tag,
                    "parts",
                    PROBE,
                    work,
                    cargo_target,
                    probe_cache,
                    prune_cargo_target=prune_cargo_target,
                )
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
            source = work / f"source-{tag}"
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
    """Like `fetch_release_seed`, returning None on HTTP 404 for optional B-tier targets."""
    entry = target(target_id)
    try:
        return fetch_release_seed(tag, target_id, dest, include_app=include_app)
    except urllib.error.HTTPError as error:
        if error.code == 404 and target_tier(entry) == "B":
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
    profile = work / f"delta-from-{tag}"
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
                binary = _ensure_probe_binary(
                    tag,
                    "delta",
                    DELTA_PROBE,
                    work,
                    cargo_target,
                    probe_cache,
                    prune_cargo_target=prune_cargo_target,
                )
                output = _run(
                    [str(binary), "upgrade_delta_probe", "--nocapture", "--test-threads", "1"],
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
            source = work / f"source-{tag}"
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
    parser.add_argument("--work", type=Path, default=ROOT / "build" / "upgrade-check")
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
    args = parser.parse_args()
    release_version = args.version or version()
    work = args.work.resolve()
    work.mkdir(parents=True, exist_ok=True)
    cargo_target = (args.cargo_target or work / "cargo-target").resolve()
    probe_cache = args.probe_cache.resolve() if args.probe_cache else None
    if args.payload is not None and args.payload.is_dir():
        names = update_files(target(args.target), release_version)
        args.payload = args.payload / names["engine_manifest"]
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
        cargo_target=cargo_target,
        candidate_engine_id=args.candidate_engine_id,
    )
    entry = target(args.target)
    host_os, host_arch = _current_host_os_arch()
    native_host = (entry["platform"], UPDATE_ARCH[entry["architecture"]]) == (host_os, host_arch)

    problems: list[str] = []
    for tag in args.tags or OLDER_RELEASES:
        if not _older(tag, release_version):
            print(f"skip update {tag} -> {release_version}: not an older release")
            continue
        skip_reason = _target_unavailable_in_release(tag, args.target)
        if skip_reason is not None:
            print(f"update {tag} -> {release_version} ({args.target}): skipped: {skip_reason}")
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
                    fetched_dir = work / f"fetched-seed-{tag}"
                    include_app = bool(args.app_archive and entry["platform"] == "macos")
                    fetched = fetch_release_seed_if_present(
                        tag, args.target, fetched_dir, include_app=include_app
                    )
                    if fetched is None:
                        print(
                            f"skip delta  {tag} -> {release_version} ({args.target}): "
                            f"B-tier target was not published in {tag}"
                        )
                        continue
                    seed_engine, seed_files, fetched_app = fetched
                    if seed_app is None:
                        seed_app = fetched_app
                try:
                    delta_found, metrics = check_delta_from(
                        tag,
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
                    f"{'FAIL' if delta_found else 'ok  '} delta  {tag} -> {release_version} ({args.target})"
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
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
