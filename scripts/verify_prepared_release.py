#!/usr/bin/env python3
"""Check the complete target matrix and exact set of bounded public downloads.

With --feed, check the update feed instead: one entry per release target, each
with its edition's backend, kind, engine identity and an engine package, files below
GitHub's size limit, and AppImage parts that add up to the package. Every signature is
verified against the updater public key, over the local copies of the files (--files)
and over each entry's two signed release statements (format 1 and format 2). Each
engine file list must name exactly the files its engine package unpacks, and the engine
inside the Mac app archive must be exactly that list, as the app requires before it takes
the engine from there instead of downloading the engine package.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import gzip
import hashlib
import json
import os
import re
import subprocess
import tarfile
import unicodedata
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path, PurePath

from prepare_engine_payload import (
    BACKENDS,
    LEGACY_PART_FIELDS,
    LEGACY_UPDATE_FIELDS,
    _JoinedParts,
    engine_files_document,
    inspect_payload,
    legacy_update_manifest,
)
from previous_engine_files import (
    LIST_PATH as PREVIOUS_ENGINE_FILES_PATH,
)
from previous_engine_files import (
    normalize_release_version,
    read_releases,
)
from release_targets import (
    UPDATE_ARCH,
    engine_id,
    feed_targets,
    platform_key,
    required_feed_targets,
    target_tier,
    update_files,
    validate_manifest,
    version,
)
from release_targets import (
    protocol_version as current_protocol_version,
)
from release_targets import (
    target as lookup_target,
)

MAX_PUBLIC_ASSET_BYTES = 2 * 1024**3
SHA256_RE = re.compile(r"[0-9a-f]{64}")
ROOT = Path(__file__).resolve().parents[1]
PUBLIC_KEY = ROOT / "packaging/updates/production.pub"

# Minisign verification as the app does it (minisign-verify, prehashed signatures only):
# Ed25519 after RFC 8032 over the BLAKE2b-512 digest that tauri signer signs.
_P = 2**255 - 19
_Q = 2**252 + 27742317777372353535851937790883648493
_D = -121665 * pow(121666, _P - 2, _P) % _P
_SQRT_M1 = pow(2, (_P - 1) // 4, _P)
_Point = tuple[int, int, int, int]


def _add(a: _Point, b: _Point) -> _Point:
    p1 = (a[1] - a[0]) * (b[1] - b[0]) % _P
    p2 = (a[1] + a[0]) * (b[1] + b[0]) % _P
    c = 2 * a[3] * b[3] * _D % _P
    d = 2 * a[2] * b[2] % _P
    e, f, g, h = p2 - p1, d - c, d + c, p2 + p1
    return (e * f % _P, g * h % _P, f * g % _P, e * h % _P)


def _mul(scalar: int, point: _Point) -> _Point:
    result: _Point = (0, 1, 1, 0)
    while scalar:
        if scalar & 1:
            result = _add(result, point)
        point = _add(point, point)
        scalar >>= 1
    return result


def _recover_x(y: int, sign: int) -> int | None:
    if y >= _P:
        return None
    x2 = (y * y - 1) * pow(_D * y * y + 1, _P - 2, _P) % _P
    if x2 == 0:
        return None if sign else 0
    x = pow(x2, (_P + 3) // 8, _P)
    if (x * x - x2) % _P:
        x = x * _SQRT_M1 % _P
    if (x * x - x2) % _P:
        return None
    return _P - x if (x & 1) != sign else x


def _decompress(data: bytes) -> _Point | None:
    y = int.from_bytes(data, "little")
    sign, y = y >> 255, y & ((1 << 255) - 1)
    x = _recover_x(y, sign)
    return None if x is None else (x, y, 1, x * y % _P)


_GY = 4 * pow(5, _P - 2, _P) % _P
_GX = _recover_x(_GY, 0) or 0
_G: _Point = (_GX, _GY, 1, _GX * _GY % _P)


def _ed25519(public: bytes, message: bytes, signature: bytes) -> bool:
    a, r = _decompress(public), _decompress(signature[:32])
    s = int.from_bytes(signature[32:], "little")
    if a is None or r is None or s >= _Q:
        return False
    # Reject small-order public keys (including identity) before the equation.
    cofactored = _mul(8, a)
    if cofactored[0] == 0 and (cofactored[1] - cofactored[2]) % _P == 0:
        return False
    h = int.from_bytes(hashlib.sha512(signature[:32] + public + message).digest(), "little")
    left, right = _mul(s, _G), _add(r, _mul(h % _Q, a))
    return (left[0] * right[2] - right[0] * left[2]) % _P == 0 and (
        left[1] * right[2] - right[1] * left[2]
    ) % _P == 0


def minisign_verify(public_key: str, signature: str, chunks: Iterable[bytes]) -> bool:
    """Whether ``signature`` (tauri signer's base64 text) signs the bytes of ``chunks``."""
    try:
        key = base64.b64decode(base64.b64decode(public_key).decode().splitlines()[-1])
        lines = base64.b64decode(signature, validate=True).decode().splitlines()
        blob, trusted, global_signature = (
            base64.b64decode(lines[1]),
            lines[2],
            base64.b64decode(lines[3]),
        )
    except (binascii.Error, ValueError, IndexError, UnicodeDecodeError):
        return False
    if (
        len(key) != 42
        or key[:2] != b"Ed"
        or len(blob) != 74
        or blob[:2] != b"ED"
        or blob[2:10] != key[2:10]
        or not trusted.startswith("trusted comment: ")
        or len(global_signature) != 64
    ):
        return False
    digest = hashlib.blake2b(digest_size=64)
    for chunk in chunks:
        digest.update(chunk)
    comment = trusted.removeprefix("trusted comment: ").encode()
    return _ed25519(key[10:], digest.digest(), blob[10:]) and _ed25519(
        key[10:], blob[10:] + comment, global_signature
    )


def _read(paths: list[Path]) -> Iterator[bytes]:
    for path in paths:
        with path.open("rb") as stream:
            yield from iter(lambda: stream.read(4 * 1024 * 1024), b"")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def expected_assets(output: Path) -> dict[str, tuple[Path, str]]:
    listing = output / "release-files.txt"
    paths = [Path(line) for line in listing.read_text(encoding="utf-8").splitlines() if line]
    index = json.loads((output / "release-index.json").read_text())
    public = index.get("public_assets")
    if not isinstance(public, list) or not public:
        raise ValueError("release index has no verified public assets")
    wanted = {item["filename"] for item in public} | {"SHA256SUMS", "release-index.json"}
    if len(paths) != len(wanted) or {path.name for path in paths} != wanted:
        raise ValueError("release file list does not match the verified release index")
    result: dict[str, tuple[Path, str]] = {}
    for path in paths:
        resolved = path.resolve()
        if not resolved.is_relative_to(output.resolve()) or PurePath(path.name).name != path.name:
            raise ValueError(f"release file escaped prepared output: {path}")
        if not path.is_file() or path.name in result:
            raise ValueError(f"release file is missing or duplicated: {path.name}")
        if path.stat().st_size >= MAX_PUBLIC_ASSET_BYTES:
            raise ValueError(f"release asset exceeds GitHub's size limit: {path.name}")
        result[path.name] = (path, sha256(path))
    if set(result) & {"release-files.txt", "matrix-selection.json"}:
        raise ValueError("private preparation manifests must not be public assets")
    if not {"SHA256SUMS", "release-index.json"}.issubset(result):
        raise ValueError("SHA256SUMS and release-index.json are required public assets")
    for item in public:
        path, digest = result[item["filename"]]
        if digest != item["sha256"] or path.stat().st_size != item["size"]:
            raise ValueError(f"public asset differs from verified index: {path.name}")
    return result


def _semver_key(text: str) -> tuple:
    core, _, pre = normalize_release_version(text).partition("-")
    pre_key = (
        tuple(
            (0, int(part)) if part.isascii() and part.isdigit() else (1, part)
            for part in pre.split(".")
        )
        if pre
        else ()
    )
    return (*(int(part) for part in core.split(".")), 0 if pre else 1, pre_key)


def _published_releases() -> tuple[str, ...]:
    from upgrade_check import OLDER_RELEASES

    return OLDER_RELEASES


def last_published_release(
    release_version: str,
    older_releases: Iterable[str] | None = None,
    *,
    target_id: str | None = None,
    target_releases: Mapping[str, Iterable[str]] | None = None,
) -> str | None:
    """The latest published release version strictly older than `release_version`, or None.

    For a B-tier target, `target_releases` supplies the releases that actually included that
    target so a hotfix or release without it does not break the check.
    """
    target_key = _semver_key(release_version)
    if target_id is not None and target_tier(lookup_target(target_id)) == "B":
        if target_releases is not None:
            candidates: tuple[str, ...] = tuple(target_releases.get(target_id, ()))
        else:
            candidates = _published_releases() if older_releases is None else tuple(older_releases)
    else:
        candidates = _published_releases() if older_releases is None else tuple(older_releases)
    older = [normalize_release_version(tag) for tag in candidates if _semver_key(tag) < target_key]
    return max(older, key=_semver_key) if older else None


def check_previous_engine_files(
    release_version: str,
    *,
    list_path: Path | None = None,
    older_releases: Iterable[str] | None = None,
    target_id: str | None = None,
    target_releases: Mapping[str, Iterable[str]] | None = None,
) -> None:
    """Fail release verification when the last published release is missing from
    `packaging/windows/previous-engine-files.txt`.

    For a B-tier target, checks against the last release that shipped that target.
    """
    expected = last_published_release(
        release_version,
        older_releases,
        target_id=target_id,
        target_releases=target_releases,
    )
    if expected is None:
        return
    target_path = PREVIOUS_ENGINE_FILES_PATH if list_path is None else list_path
    if not target_path.is_file():
        raise ValueError(
            f"missing {target_path.name}; add the last published release {expected} "
            "with scripts/previous_engine_files.py add"
        )
    recorded = read_releases(target_path)
    if expected not in recorded:
        raise ValueError(
            f"{target_path.name} is missing the last published release {expected} "
            "(run scripts/previous_engine_files.py add)"
        )


MACOS_X86_64_REQUIRED_NOTICE_TOKENS: tuple[tuple[str, str], ...] = (
    ("libiomp5.dylib", "Intel OpenMP libiomp5.dylib"),
    ("1997-2022", "Intel OpenMP 2022 copyright"),
    ("Intel End User License Agreement for Developer Tools", "Intel Developer Tools EULA"),
    ("7.3", "Intel EULA Section 7.3 liability limitation"),
    ("$100", "Intel EULA $100 cumulative liability cap"),
    ("reverse engineered, decompiled or disassembled", "Intel EULA Section 2.1.D(2) pass-through"),
    ("libtorch_cpu.dylib", "MKL statically linked in libtorch_cpu.dylib"),
    ("Intel Simplified Software License", "Intel MKL ISSL"),
    ("ONNX Runtime 1.23.2", "ONNX Runtime 1.23.2"),
    ("rawpy 0.25.1", "rawpy 0.25.1"),
    ("0.21.4", "LibRaw 0.21.4"),
)


def verify_macos_x86_64_notices_text(notices_text: str) -> None:
    """Fail closed if THIRD_PARTY_NOTICES.md omits required Intel Mac (x86_64) notices."""
    collapsed = " ".join(notices_text.split())
    missing = [
        f"{label} ({token!r})"
        for token, label in MACOS_X86_64_REQUIRED_NOTICE_TOKENS
        if token not in collapsed
    ]
    if missing:
        raise ValueError(
            "macOS x86_64 THIRD_PARTY_NOTICES.md is missing required notices: " + ", ".join(missing)
        )


def verify_macos_x86_64_source_bundle(source_bundle: Path) -> None:
    """Verify an Intel Mac (x86_64) corresponding-source-and-notices archive or directory."""
    if not source_bundle.exists():
        raise ValueError(f"macOS x86_64 source bundle does not exist: {source_bundle}")
    notices_text: str | None = None
    members: list[str] = []
    if source_bundle.is_dir():
        for path in sorted(source_bundle.rglob("*")):
            if path.is_file():
                rel = path.relative_to(source_bundle).as_posix()
                members.append(rel)
                if rel == "THIRD_PARTY_NOTICES.md" or rel.endswith("/THIRD_PARTY_NOTICES.md"):
                    notices_text = path.read_text(encoding="utf-8", errors="replace")
    else:
        with tarfile.open(source_bundle, "r:*") as archive:
            for member in archive.getmembers():
                if not member.isfile():
                    continue
                name = member.name
                while name.startswith("./"):
                    name = name[2:]
                members.append(name)
                if name == "THIRD_PARTY_NOTICES.md" or name.endswith("/THIRD_PARTY_NOTICES.md"):
                    extracted = archive.extractfile(member)
                    if extracted is not None:
                        notices_text = extracted.read().decode("utf-8", errors="replace")
    if notices_text is None:
        raise ValueError(
            f"macOS x86_64 source bundle {source_bundle.name} is missing THIRD_PARTY_NOTICES.md"
        )
    verify_macos_x86_64_notices_text(notices_text)
    has_libraw = any(
        "extra-sources/libraw/" in m and ("LibRaw-0.21.4" in m or "rawpy-0.25.1" in m)
        for m in members
    )
    if not has_libraw:
        raise ValueError(
            f"macOS x86_64 source bundle {source_bundle.name} is missing LibRaw-0.21.4 / "
            "rawpy-0.25.1 corresponding source under extra-sources/libraw/"
        )
    has_ort_notice = any(
        m.endswith("ThirdPartyNotices.txt")
        or ("onnxruntime-1.23.2.dist-info/" in m and "LICENSE" in m.upper())
        for m in members
    )
    if not has_ort_notice:
        raise ValueError(
            f"macOS x86_64 source bundle {source_bundle.name} is missing ONNX Runtime "
            "ThirdPartyNotices.txt"
        )


def verify_macos_x86_64_app_archive(archive: Path) -> None:
    """Verify the macOS x86_64 .app.tar.gz bundle ships required Intel Mac notices."""
    notices_text: str | None = None
    with gzip.GzipFile(archive, mode="rb") as decoded:
        with tarfile.open(fileobj=decoded, mode="r|") as stream:
            for member in stream:
                if not member.isfile():
                    continue
                if member.name.endswith("/THIRD_PARTY_NOTICES.md"):
                    data = stream.extractfile(member)
                    if data is not None:
                        notices_text = data.read().decode("utf-8", errors="replace")
    if notices_text is None:
        raise ValueError(
            f"macOS x86_64 app archive {archive.name} is missing THIRD_PARTY_NOTICES.md"
        )
    verify_macos_x86_64_notices_text(notices_text)


def verify(
    output: Path,
    manifest_path: Path,
    commit: str,
    *,
    previous_engine_files: Path | None = None,
) -> None:
    manifest = json.loads(manifest_path.read_text())
    validate_manifest(manifest)
    check_previous_engine_files(manifest["version"], list_path=previous_engine_files)
    index = json.loads((output / "release-index.json").read_text())
    all_ids = {target["id"] for target in manifest["artifacts"]}
    required_ids = {target["id"] for target in manifest["artifacts"] if not target.get("optional")}
    installer_ids = {target["id"] for target in index["installers"]}
    source_ids = set(index["source_matrix"])
    if (
        index["repository_commit"] != commit
        or index["version"] != manifest["version"]
        or not (required_ids <= installer_ids <= all_ids)
        or source_ids != installer_ids
    ):
        raise ValueError("prepared release is missing targets or has a different identity")
    assets = expected_assets(output)
    # Preparation also keeps private build manifests, so validate the checksum
    # set directly rather than treating those private files as public downloads.
    checksums = parse_checksums((output / "SHA256SUMS").read_text().splitlines())
    if checksums != {
        name: digest
        for name, (_path, digest) in assets.items()
        if name not in {"SHA256SUMS", "release-index.json"}
    }:
        raise ValueError("prepared checksums do not cover exactly the public payloads")
    if "macos-x86_64-cpu" in installer_ids:
        # source_ids == installer_ids above, so the Intel Mac edition has a source entry.
        source_entry = index["source_matrix"]["macos-x86_64-cpu"]
        source_name = (
            source_entry["filename"] if isinstance(source_entry, dict) else str(source_entry)
        )
        source_path = assets[source_name][0] if source_name in assets else (output / source_name)
        # Raises when the bundle is absent: its notices are checked before release.
        verify_macos_x86_64_source_bundle(source_path)
    skipped = sorted(all_ids - installer_ids)
    note = f" (optional B-tier omitted: {', '.join(skipped)})" if skipped else ""
    print(
        f"Verified {len(installer_ids)} backend distributions and {len(assets)} public files{note}"
    )


def parse_checksums(lines: list[str]) -> dict[str, str]:
    """`<sha256>  <name>` lines; a repeated or malformed line is an error, never a winner."""
    checksums: dict[str, str] = {}
    for line in lines:
        match = re.fullmatch(r"([0-9a-f]{64})  ([^\s/]+)", line)
        if not match or match[2] in checksums:
            raise ValueError(f"bad or repeated line in the checksum file: {line!r}")
        checksums[match[2]] = match[1]
    return checksums


def _signature(value: object, label: str) -> None:
    try:
        decoded = base64.b64decode(str(value), validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"{label} has no minisign signature") from error
    if not decoded.startswith(b"untrusted comment:"):
        raise ValueError(f"{label} has no minisign signature")


def _https_under(url: object, base: str, name: str, label: str) -> None:
    if url != f"{base}/{name}" or not base.startswith("https://"):
        raise ValueError(f"{label} must be {name} under {base} over HTTPS, not {url!r}")


def _download(item: object, base: str, name: str, label: str) -> int:
    if not isinstance(item, dict) or item.get("name") != name:
        raise ValueError(f"{label} must be the file {name}")
    _https_under(item.get("url"), base, name, label)
    size = item.get("size")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 < size < MAX_PUBLIC_ASSET_BYTES:
        raise ValueError(f"{label} needs a size below GitHub's 2 GiB file limit")
    if not SHA256_RE.fullmatch(str(item.get("sha256", ""))):
        raise ValueError(f"{label} needs a SHA-256 digest")
    _signature(item.get("signature"), label)
    return size


class _LocalFiles:
    """The release files on this computer, found by name below the given folders."""

    def __init__(self, folders: list[Path]):
        self.paths: dict[str, set[Path]] = {}
        for folder in folders:
            for path in folder.rglob("*"):
                if path.is_file():
                    self.paths.setdefault(path.name, set()).add(path.resolve())

    def __call__(self, name: str) -> Path:
        found = self.paths.get(name, set())
        if len(found) != 1:
            raise ValueError(f"expected exactly one local copy of {name}, found {len(found)}")
        return next(iter(found))


def _signed_file(item: dict, paths: list[Path], public_key: str, label: str) -> None:
    """The local bytes have the entry's size and digest, and its signature signs them."""
    digest = hashlib.sha256()
    size = 0
    for chunk in _read(paths):
        digest.update(chunk)
        size += len(chunk)
    if (digest.hexdigest(), size) != (item.get("sha256"), item.get("size")):
        raise ValueError(f"{label}: the local file does not match its feed entry")
    if not minisign_verify(public_key, str(item.get("signature", "")), _read(paths)):
        raise ValueError(f"{label} has no valid signature from the updater key")


def _stated(file: object) -> dict:
    file = file if isinstance(file, dict) else {}
    return {"name": file.get("name"), "size": file.get("size"), "sha256": file.get("sha256")}


def _signed_statement(key: str, contract: dict, field: str, public_key: str) -> dict:
    try:
        data = base64.b64decode(str(contract.get(field, "")), validate=True)
    except (binascii.Error, ValueError) as error:
        raise ValueError(f"{key} has no signed release statement ({field})") from error
    if not data or not minisign_verify(
        public_key, str(contract.get(f"{field}_signature", "")), [data]
    ):
        raise ValueError(f"{key} has no signed release statement from the updater key ({field})")
    return json.loads(data)


def _statement(
    key: str, contract: dict, release_version: str, channel: str, public_key: str
) -> None:
    """The entry carries both signed release statements, and each states exactly what the
    entry says: format 1 for clients before 0.3.8, format 2 (which also covers the package
    size and the part lists) for the current app."""
    engine = contract.get("engine") or {}
    common = {
        "version": release_version,
        "channel": channel,
        "target": key,
        "backend": contract.get("backend"),
        "kind": contract.get("kind"),
        "protocol": contract.get("protocol"),
        "engine_id": contract.get("engine_id"),
        "unpacked_size": contract.get("unpacked_size"),
        "sha256": contract.get("sha256"),
    }
    expected = {
        "statement": {
            **common,
            "schema_version": 1,
            "engine_manifest_sha256": (engine.get("manifest") or {}).get("sha256"),
        },
        "statement_v2": {
            **common,
            "schema_version": 2,
            "size": contract.get("size"),
            "parts": [_stated(part) for part in contract.get("parts") or []],
            "engine_manifest": _stated(engine["manifest"]) if engine.get("manifest") else None,
            "engine_parts": [_stated(part) for part in engine.get("parts") or []],
        },
    }
    for field, wanted in expected.items():
        if _signed_statement(key, contract, field, public_key) != wanted:
            raise ValueError(f"{key}: the signed release statement does not match the entry")


def legacy_update_problem(data: bytes) -> str | None:
    """Why the updaters of 0.4.0 and 0.5.0 would refuse this engine manifest, or None.

    Their rules (engine_payload.rs install_manifest at v0.4.0-beta and v0.5.0-beta):
    exactly the legacy fields, schema 1, format tar.gz.parts, an upper-case backend,
    1 to 64 parts with exactly filename, size and sha256, and bounded counts and sizes.
    """
    try:
        manifest = json.loads(data)
    except ValueError as error:
        return f"not JSON ({error})"
    if not isinstance(manifest, dict) or set(manifest) != set(LEGACY_UPDATE_FIELDS):
        extra = (
            sorted(set(manifest) - set(LEGACY_UPDATE_FIELDS)) if isinstance(manifest, dict) else []
        )
        return f"fields must be exactly {list(LEGACY_UPDATE_FIELDS)} (unknown: {extra})"
    parts = manifest["parts"]
    if (
        manifest["schema_version"] != 1
        or manifest["format"] != "tar.gz.parts"
        or manifest["backend"] not in BACKENDS
        or not isinstance(parts, list)
        or not 0 < len(parts) <= 64
        or not isinstance(manifest["file_count"], int)
        or not 0 < manifest["file_count"] <= 100_000
        or not isinstance(manifest["unpacked_bytes"], int)
        or not 0 < manifest["unpacked_bytes"] <= 100 * 1024**3
    ):
        return "schema, format, backend, part count, file count or size outside the legacy rules"
    for part in parts:
        if not isinstance(part, dict) or set(part) != set(LEGACY_PART_FIELDS):
            return f"each part must have exactly {list(LEGACY_PART_FIELDS)}"
    return None


def _engine_manifest(
    key: str,
    contract: dict,
    engine_parts: list,
    path: Path,
    *,
    release_version: str,
    target: dict,
    protocol: int,
    identity: str,
    update_path: Path | None = None,
) -> None:
    """The engine manifest lists the parts the feed names, the entry reserves room for the
    engine it unpacks, and the feed's update form is one every supported client reads."""
    payload = json.loads(path.read_bytes())
    if (
        payload.get("schema_version") != 2
        or payload.get("version") != release_version
        or payload.get("os") != target["platform"]
        or payload.get("arch") != UPDATE_ARCH[target["architecture"]]
        or payload.get("protocol_version") != protocol
        or payload.get("engine_id") != identity
    ):
        raise ValueError(f"{key}: the engine manifest does not carry matching schema 2 metadata")
    listed = [
        (part.get("filename"), part.get("size"), part.get("sha256"))
        for part in payload.get("parts", [])
    ]
    named = [(part["name"], part["size"], part["sha256"]) for part in engine_parts]
    if listed != named:
        raise ValueError(
            f"{key}: the engine manifest does not list the engine parts the feed names"
        )
    if contract["unpacked_size"] < payload.get("unpacked_bytes", 0):
        raise ValueError(f"{key}: unpacked_size is below the engine's unpacked size")
    # Older clients update from the feed's manifest: it must be the legacy form of this one,
    # in a shape every supported updater accepts.
    if update_path is not None:
        update = update_path.read_bytes()
        problem = legacy_update_problem(update)
        if problem:
            raise ValueError(
                f"{key}: updaters of 0.4.0 and 0.5.0 would refuse {update_path.name}: {problem}"
            )
        if update != legacy_update_manifest(payload):
            raise ValueError(
                f"{key}: the engine manifest the feed names ({update_path.name}) does not "
                "describe the engine package"
            )


def _engine_file_list(
    key: str, list_path: Path, manifest_path: Path, parts_folder: Path, target: dict, files: dict
) -> None:
    """The signed file list names exactly the files the engine package unpacks."""
    manifest = json.loads(manifest_path.read_bytes())
    try:
        _, unpacked = inspect_payload(
            manifest,
            parts_folder,
            files["engine_prefix"],
            files["payload_backend"],
            files["worker"],
        )
    except ValueError as error:
        raise ValueError(f"{key}: the engine package cannot be read: {error}") from error
    if list_path.read_bytes() != engine_files_document(manifest, unpacked):
        raise ValueError(
            f"{key}: {list_path.name} is not the file list of the {target['id']} engine package"
        )


# Where a Mac update reads its engine in the app archive, below the bundle's own folder.
ENGINE_IN_APP = ("Contents", "Resources", "engine")
MAX_TRAILING_BYTES = 1024 * 1024


def _filesystem_component_key(component: str) -> str:
    return unicodedata.normalize("NFD", component).lower()


def _check_no_filesystem_aliases(paths: Iterable[str], label: str) -> None:
    """Reject case/NFD-equivalent parent directories, duplicate files, or file/dir collisions."""
    dirs: dict[tuple[str, str], str] = {}
    files: set[str] = set()
    for path in paths:
        parts = path.split("/")
        if not parts or any(part in ("", ".", "..") for part in parts):
            raise ValueError(f"{label} has an unsafe path: {path!r}")
        parent_key = ""
        for component in parts[:-1]:
            key = _filesystem_component_key(component)
            existing = dirs.get((parent_key, key))
            if existing is not None and existing != component:
                raise ValueError(
                    f"{label} has conflicting directory spellings on case/NFD filesystems: {path}"
                )
            dirs.setdefault((parent_key, key), component)
            parent_key = f"{parent_key}/{key}" if parent_key else key
        file_key = _filesystem_component_key(parts[-1])
        if (parent_key, file_key) in dirs:
            raise ValueError(f"{label} has a file colliding with a directory: {path}")
        full_key = f"{parent_key}/{file_key}" if parent_key else file_key
        if full_key in files:
            raise ValueError(f"{label} names a file twice (case/NFD collision): {path}")
        files.add(full_key)
    for parent_key, dir_key in dirs:
        dir_full = f"{parent_key}/{dir_key}" if parent_key else dir_key
        if dir_full in files:
            raise ValueError(f"{label} has a directory colliding with a file: {dir_full}")


def _find_engine_chunks_binary() -> Path | None:
    env_bin = os.environ.get("LOCALSR_ENGINE_CHUNKS_BIN")
    if env_bin:
        candidate = Path(env_bin)
        if candidate.is_file():
            return candidate
    suffix = ".exe" if os.name == "nt" else ""
    for profile in ("release", "debug"):
        candidate = ROOT / "desktop/src-tauri/target" / profile / f"engine-chunks{suffix}"
        if candidate.is_file():
            return candidate
    return None


def _run_engine_chunks_cli(args: list[str], label: str, *, required: bool = False) -> None:
    binary = _find_engine_chunks_binary()
    if binary is None:
        if required or os.environ.get("LOCALSR_REQUIRE_ENGINE_CHUNKS") == "1":
            raise ValueError(
                f"{label}: engine-chunks verifier binary is required but was not found"
            )
        return
    result = subprocess.run(
        [str(binary), *args],
        capture_output=True,
        text=True,
        check=False,
        timeout=600,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise ValueError(f"{label}: engine-chunks check failed: {detail}")


def app_archive_engine(archive: Path) -> list[tuple[str, int, str, int]]:
    """The engine in a Mac app archive, read by the app's rules
    (``desktop/src-tauri/src/app_archive_engine.rs``): path, size, SHA-256 and permission bits
    of every file under ``<bundle>/Contents/Resources/engine``, sorted by path. Raises
    ValueError for what the app refuses there: a second bundle, an unsafe path, anything but
    a folder above the engine, anything but a plain regular file in it (no link, special
    file, contiguous or sparse entry of any kind), trailing excess bytes, and a path that
    repeats or aliases in case or Unicode NFD form."""
    bundle = None
    seen: set[str] = set()
    found = []
    with gzip.GzipFile(archive, mode="rb") as decoded:
        with tarfile.open(fileobj=decoded, mode="r|") as stream:
            for member in stream:
                names = member.name.rstrip("/").split("/")
                if member.name.startswith("/") or any(name in ("", ".", "..") for name in names):
                    raise ValueError(f"the app archive has an unsafe path: {member.name!r}")
                if bundle is None:
                    bundle = names[0]
                elif names[0] != bundle:
                    raise ValueError("the app archive holds more than one bundle")
                rest = names[1:]
                shared = 0
                for name, folder in zip(rest, ENGINE_IN_APP, strict=False):
                    if name != folder:
                        break
                    shared += 1
                if shared == len(rest):
                    if not member.isdir():
                        raise ValueError(f"the app archive's {member.name} is not a plain folder")
                    continue
                if shared < len(ENGINE_IN_APP) or member.isdir():
                    continue
                relative = "/".join(rest[len(ENGINE_IN_APP) :])
                if "\\" in relative or ":" in relative:
                    raise ValueError(f"the app archive's engine has an unsafe path: {relative}")
                normalized = "/".join(
                    _filesystem_component_key(part) for part in relative.split("/")
                )
                if normalized in seen:
                    raise ValueError(f"the app archive names an engine file twice: {relative}")
                seen.add(normalized)
                # The app reads only a plain regular file (type 0 or NUL). Python's isreg() also
                # takes contiguous ("7") and GNU sparse ("S") entries, and decodes PAX sparse
                # files back to their real name, which the app (tar crate) does not.
                if (
                    member.type not in (tarfile.REGTYPE, tarfile.AREGTYPE)
                    or member.issparse()
                    or any(key.startswith("GNU.sparse.") for key in member.pax_headers)
                ):
                    raise ValueError(
                        "the app archive's engine holds a link or special file, or a sparse or "
                        f"contiguous entry: {relative}"
                    )
                digest = hashlib.sha256()
                size = 0
                data = stream.extractfile(member)
                while chunk := data.read(4 * 1024 * 1024):
                    digest.update(chunk)
                    size += len(chunk)
                found.append((relative, size, digest.hexdigest(), member.mode & 0o777))
        trailing = decoded.read(MAX_TRAILING_BYTES + 1)
        if len(trailing) > MAX_TRAILING_BYTES:
            raise ValueError("the app archive has excess data after its end")
    _check_no_filesystem_aliases([item[0] for item in found], "the app archive's engine")
    return sorted(found)


def engine_package_modes(manifest: dict, parts_folder: Path) -> dict[str, int]:
    """The permission bits of every file the engine package unpacks (``parts_folder`` holds
    its parts, which ``inspect_payload`` has already checked)."""
    modes = {}
    joined = _JoinedParts([parts_folder / part["filename"] for part in manifest["parts"]])
    with (
        gzip.GzipFile(fileobj=joined, mode="rb") as decoded,
        tarfile.open(fileobj=decoded, mode="r|") as archive,
    ):
        for member in archive:
            modes[member.name] = member.mode & 0o777
    return modes


def _app_archive_engine(key: str, archive: Path, list_path: Path, modes: dict[str, int]) -> None:
    """The Mac update takes its engine from the app archive when it is exactly the listed
    one (step 0 of docs/design/delta-updates.md); otherwise every Mac update downloads the
    engine package again, which works but costs about 500 MB, so a release must not.
    The signed list has no permission bits, so they are compared with the engine package's:
    the engine installs with the modes of whichever archive it comes from, and a worker
    that starts from one and not the other would never fall back."""
    listed = sorted(
        (file["path"], file["size"], file["sha256"])
        for file in json.loads(list_path.read_bytes())["files"]
    )
    try:
        found = app_archive_engine(archive)
    except (ValueError, tarfile.TarError, OSError, EOFError) as error:
        raise ValueError(f"{key}: the app archive's engine cannot be read: {error}") from error
    if [file[:3] for file in found] != listed:
        differing = sorted(set(file[:3] for file in found) ^ set(listed))[:3]
        raise ValueError(
            f"{key}: the engine in {archive.name} is not the engine its file list names "
            f"(first differences: {differing})"
        )
    different = sorted(path for path, *_, mode in found if modes.get(path) != mode)
    if different:
        raise ValueError(
            f"{key}: the engine in {archive.name} has other file modes than the engine package "
            f"(first differences: {different[:3]})"
        )
    _run_engine_chunks_cli(
        ["verify-app-archive", "--archive", str(archive), "--engine-files", str(list_path)],
        f"{key} app archive",
    )


def verify_feed(
    feed_path: Path,
    commit: str,
    *,
    files: list[Path],
    release_version: str | None = None,
    public_key: str | None = None,
    host: str | None = None,
    previous_engine_files: Path | None = None,
) -> None:
    """Check that the feed serves every edition its own complete, signed update.

    Every file is expected under the release's own download URL, or under `host` when
    that is named; never under whatever prefix the feed happens to use.
    """
    release_version = release_version or version()
    check_previous_engine_files(release_version, list_path=previous_engine_files)
    public_key = public_key or PUBLIC_KEY.read_text(encoding="utf-8").strip()
    local = _LocalFiles(files)
    feed = json.loads(feed_path.read_text(encoding="utf-8"))
    if feed.get("version") != release_version:
        raise ValueError(f"the feed is for {feed.get('version')!r}, not {release_version!r}")
    protocol = current_protocol_version()
    channel = "beta" if "-" in release_version else "stable"
    platforms = feed.get("platforms")
    # The .deb has no entry: apt installs its updates, so it only reads the CPU entry.
    # Every Tier A feed target is required; Tier B (Labs) targets are optional.
    expected = {platform_key(target): target for target in feed_targets()}
    required = {platform_key(target): target for target in required_feed_targets()}
    present = set(platforms) if isinstance(platforms, dict) else set()
    missing_required = sorted(set(required) - present)
    unknown = sorted(present - set(expected))
    if not isinstance(platforms, dict) or missing_required or unknown:
        raise ValueError(
            "the feed must have every required release target and no unknown targets: missing "
            f"{missing_required}, unknown {unknown}"
        )
    base = host or f"https://github.com/HerRei/local-upscale/releases/download/v{release_version}"
    for key, target in expected.items():
        if key not in platforms:
            continue
        entry = platforms[key]
        files = update_files(target, release_version)
        contract = entry.get("localsr")
        if not isinstance(contract, dict):
            raise ValueError(f"{key} has no LocalSR release contract")
        identity = engine_id(target, commit)
        if (
            contract.get("channel") != channel
            or contract.get("backend") != target["update"]["backend"]
            or contract.get("kind") != target["update"]["kind"]
            or contract.get("protocol") != protocol
            or contract.get("engine_id") != identity
        ):
            raise ValueError(
                f"{key} must be the {channel} {target['update']['backend']} "
                f"{target['update']['kind']} build with engine {identity} and protocol {protocol}"
            )
        size = contract.get("size")
        unpacked = contract.get("unpacked_size")
        if (
            not isinstance(size, int)
            or not isinstance(unpacked, int)
            or size <= 0
            or unpacked < size
            or not SHA256_RE.fullmatch(str(contract.get("sha256", "")))
        ):
            raise ValueError(f"{key} needs its package size, unpacked size and digest")
        _signature(entry.get("signature"), key)
        name = files["update_package"]
        parts = contract.get("parts")
        if parts is None:
            if size >= MAX_PUBLIC_ASSET_BYTES:
                raise ValueError(f"{key}: {name} exceeds GitHub's 2 GiB file limit")
            _https_under(entry.get("url"), base, name, key)
        else:
            if not isinstance(parts, list) or not 1 < len(parts) <= 64:
                raise ValueError(f"{key} must list between 2 and 64 package parts")
            total = sum(
                _download(part, base, f"{name}.part-{index:04d}", f"{key} part {index}")
                for index, part in enumerate(parts, start=1)
            )
            if total != size:
                raise ValueError(f"{key}: the package parts do not add up to the package")
            _https_under(entry.get("url"), base, f"{name}.part-0001", key)
        # Every entry carries an engine package for clients whose installed id differs.
        engine = contract.get("engine")
        if not isinstance(engine, dict) or engine.get("id") != identity:
            raise ValueError(f"{key} has no engine package for {identity}")
        _download(
            engine.get("manifest"), base, files["engine_update_manifest"], f"{key} engine manifest"
        )
        engine_parts = engine.get("parts")
        if not isinstance(engine_parts, list) or not 0 < len(engine_parts) <= 64:
            raise ValueError(f"{key} must list between 1 and 64 engine parts")
        for index, part in enumerate(engine_parts, start=1):
            _download(
                part, base, f"{files['engine_prefix']}.part-{index:04d}", f"{key} engine {index}"
            )
        if engine.get("files") is None:
            raise ValueError(f"{key} names no signed engine file list")
        _download(engine["files"], base, files["engine_files"], f"{key} engine file list")
        has_chunks = "chunks" in engine and engine["chunks"] is not None
        has_packs = "packs" in engine and engine["packs"] is not None
        if has_chunks != has_packs:
            raise ValueError(f"{key}: engine.chunks and engine.packs must appear together")
        chunk_packs: list[dict] = []
        if has_chunks:
            _download(engine["chunks"], base, files["engine_chunks"], f"{key} engine chunk index")
            raw_packs = engine["packs"]
            if not isinstance(raw_packs, list) or not 0 < len(raw_packs) <= 64:
                raise ValueError(f"{key} must list between 1 and 64 engine chunk packs")
            for index, pack in enumerate(raw_packs, start=1):
                expected_pack = f"{files['engine_chunks_pack_prefix']}{index:04d}"
                if not isinstance(pack, dict) or pack.get("name") != expected_pack:
                    raise ValueError(f"{key} chunk pack {index} must be {expected_pack}")
                _https_under(pack.get("url"), base, expected_pack, f"{key} chunk pack {index}")
            chunk_packs = raw_packs
        elif os.environ.get("LOCALSR_REQUIRE_ENGINE_CHUNKS") == "1":
            raise ValueError(f"{key}: feed entry is missing required engine.chunks/engine.packs")
        has_app_chunks = "app_chunks" in contract and contract["app_chunks"] is not None
        has_app_packs = "app_packs" in contract and contract["app_packs"] is not None
        if has_app_chunks != has_app_packs:
            raise ValueError(f"{key}: app_chunks and app_packs must appear together")
        app_chunk_packs: list[dict] = []
        if has_app_chunks:
            if target["platform"] != "macos":
                raise ValueError(f"{key}: app_chunks is only valid for macOS targets")
            _download(
                contract["app_chunks"],
                base,
                files["app_chunks"],
                f"{key} macOS app chunk index",
            )
            raw_app_packs = contract["app_packs"]
            if not isinstance(raw_app_packs, list) or not 0 < len(raw_app_packs) <= 64:
                raise ValueError(f"{key} must list between 1 and 64 macOS app chunk packs")
            for index, pack in enumerate(raw_app_packs, start=1):
                expected_pack = f"{files['app_chunks_pack_prefix']}{index:04d}"
                if not isinstance(pack, dict) or pack.get("name") != expected_pack:
                    raise ValueError(f"{key} macOS app chunk pack {index} must be {expected_pack}")
                _https_under(
                    pack.get("url"), base, expected_pack, f"{key} macOS app chunk pack {index}"
                )
            app_chunk_packs = raw_app_packs
        elif target["platform"] == "macos" and os.environ.get("LOCALSR_REQUIRE_APP_CHUNKS") == "1":
            raise ValueError(f"{key}: macOS feed entry is missing required app_chunks/app_packs")
        # Reject filesystem-equivalent download names within one feed entry (case/NFD).
        download_names = [
            name,
            *(part["name"] for part in (parts or [])),
            *([contract["app_chunks"]["name"]] if has_app_chunks else []),
            *(pack["name"] for pack in app_chunk_packs),
            engine["manifest"]["name"],
            *(part["name"] for part in engine_parts),
            engine["files"]["name"],
            *([engine["chunks"]["name"]] if has_chunks else []),
            *(pack["name"] for pack in chunk_packs),
        ]
        seen_names: set[str] = set()
        for dl_name in download_names:
            norm_name = _filesystem_component_key(dl_name)
            if norm_name in seen_names:
                raise ValueError(f"{key}: colliding download filename {dl_name}")
            seen_names.add(norm_name)
        # The shape is right; now the signatures, over the bytes that will be published.
        _statement(key, contract, release_version, channel, public_key)
        _engine_manifest(
            key,
            contract,
            engine_parts,
            local(files["engine_manifest"]),
            release_version=release_version,
            target=target,
            protocol=protocol,
            identity=identity,
            update_path=local(files["engine_update_manifest"]),
        )
        _engine_file_list(
            key,
            local(files["engine_files"]),
            local(files["engine_manifest"]),
            local(engine_parts[0]["name"]).parent,
            target,
            files,
        )
        package = [local(part["name"]) for part in parts] if parts else [local(name)]
        _signed_file(
            {"size": size, "sha256": contract["sha256"], "signature": entry.get("signature")},
            package,
            public_key,
            key,
        )
        signed_items = [*(parts or []), engine["manifest"], *engine_parts, engine["files"]]
        if has_chunks:
            signed_items.append(engine["chunks"])
        if has_app_chunks:
            signed_items.append(contract["app_chunks"])
        for item in signed_items:
            _signed_file(item, [local(item["name"])], public_key, f"{key}: {item['name']}")
        if has_app_chunks:
            app_pack_paths = [local(pack["name"]) for pack in app_chunk_packs]
            for pack_path in app_pack_paths:
                pack_size = pack_path.stat().st_size
                if pack_size <= 0 or pack_size >= MAX_PUBLIC_ASSET_BYTES:
                    raise ValueError(
                        f"{key}: macOS app chunk pack {pack_path.name} exceeds GitHub's 2 GiB file limit"
                    )
            if len({pack_path.parent for pack_path in app_pack_paths}) != 1:
                raise ValueError(f"{key}: macOS app chunk packs must reside in one folder")
            _run_engine_chunks_cli(
                [
                    "verify-app",
                    "--index",
                    str(local(contract["app_chunks"]["name"])),
                    "--archive",
                    str(local(name)),
                    "--engine-files",
                    str(local(files["engine_files"])),
                    "--packs-dir",
                    str(app_pack_paths[0].parent),
                ],
                f"{key} macOS app chunks",
                required=os.environ.get("LOCALSR_REQUIRE_APP_CHUNKS") == "1",
            )
        if has_chunks:
            pack_paths = [local(pack["name"]) for pack in chunk_packs]
            for pack_path in pack_paths:
                pack_size = pack_path.stat().st_size
                if pack_size <= 0 or pack_size >= MAX_PUBLIC_ASSET_BYTES:
                    raise ValueError(
                        f"{key}: chunk pack {pack_path.name} exceeds GitHub's 2 GiB file limit"
                    )
            if len({pack_path.parent for pack_path in pack_paths}) != 1:
                raise ValueError(f"{key}: chunk packs must reside in one folder")
            _run_engine_chunks_cli(
                [
                    "verify",
                    "--index",
                    str(local(engine["chunks"]["name"])),
                    "--engine-files",
                    str(local(files["engine_files"])),
                    "--packs-dir",
                    str(pack_paths[0].parent),
                ],
                f"{key} engine chunks",
            )
        if target["platform"] == "macos":
            _app_archive_engine(
                key,
                local(name),
                local(files["engine_files"]),
                engine_package_modes(
                    json.loads(local(files["engine_manifest"]).read_bytes()),
                    local(engine_parts[0]["name"]).parent,
                ),
            )
            if target["id"] == "macos-x86_64-cpu":
                verify_macos_x86_64_app_archive(local(name))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, nargs="?")
    parser.add_argument("--manifest", type=Path)
    parser.add_argument("--commit", required=True)
    parser.add_argument("--feed", type=Path, help="Check this update feed (beta.json)")
    parser.add_argument(
        "--files",
        type=Path,
        action="append",
        default=[],
        help="Folder holding local copies of the feed's files (repeatable)",
    )
    parser.add_argument("--version", help="Release version of the feed (default: pyproject)")
    parser.add_argument(
        "--host", help="Download URL prefix of the feed (default: the GitHub release)"
    )
    parser.add_argument("--public-key", type=Path, help="Updater public key (default: production)")
    parser.add_argument(
        "--previous-engine-files",
        type=Path,
        default=PREVIOUS_ENGINE_FILES_PATH,
        help="Path to packaging/windows/previous-engine-files.txt",
    )
    args = parser.parse_args()
    if args.feed:
        if not args.files:
            parser.error("--feed needs --files: the signatures are checked over the files")
        verify_feed(
            args.feed,
            args.commit,
            files=args.files,
            release_version=args.version,
            public_key=args.public_key.read_text().strip() if args.public_key else None,
            host=args.host,
            previous_engine_files=args.previous_engine_files,
        )
        print(f"Verified {len(feed_targets())} update targets and their signatures in {args.feed}")
    if args.output or args.manifest:
        if not (args.output and args.manifest):
            parser.error("checking a prepared release needs the output folder and --manifest")
        verify(
            args.output,
            args.manifest,
            args.commit,
            previous_engine_files=args.previous_engine_files,
        )
    elif not args.feed:
        parser.error("give a prepared release output with --manifest, or --feed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
