#!/usr/bin/env python3
"""Generate and validate the complete desktop release matrix from one registry."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REGISTRY = ROOT / "ci" / "tauri-targets.json"
PUBLIC_KEY = ROOT / "packaging" / "updates" / "production.pub"
# UpdateConfig::target() in desktop/src-tauri/src/updates.rs builds the same key from
# std::env::consts: <os>-<arch>-<backend>-<kind>, with "darwin" for macOS.
# `deb` is a Debian package that apt installs and updates: it has no feed entry of its own
# and reads the `native` entries of its engine's target (UpdateConfig::feed_config()).
UPDATE_OS = {"macos": "darwin", "windows": "windows", "linux": "linux"}
UPDATE_ARCH = {"arm64": "aarch64", "x86_64": "x86_64"}
UPDATE_KINDS = {"native", "portable", "deb"}
TIERS = {"A", "B"}
# What each package's "signing" field may claim, by platform. It records what the release
# tooling really does: release_macos_beta.sh and release_macos_intel.sh sign with Developer ID
# and notarize; windows-installers.yml builds without --require-signing, so the installers carry
# no Authenticode signature (docs/download.md); Linux packages have SHA-256 checksums. Their
# updater files are signed separately (beta_update_signing.py). Change an entry here only
# together with the tooling that makes the new claim true.
SIGNING_BY_PLATFORM = {
    "macos": "developer-id-notarized",
    "windows": "unsigned-direct-installer",
    "linux": "sha256",
}
COMMIT_RE = re.compile(r"[0-9a-f]{40}")
# Bump when this hashing recipe itself changes; release tooling edits are not engine inputs.
ENGINE_ID_SCHEME = 1


def _valid_update(target: dict) -> bool:
    update = target.get("update")
    return (
        isinstance(update, dict)
        and set(update) == {"backend", "kind"}
        and isinstance(update["backend"], str)
        and re.fullmatch(r"[a-z0-9]+", update["backend"]) is not None
        and update["kind"] in UPDATE_KINDS
        and target.get("platform") in UPDATE_OS
        and target.get("architecture") in UPDATE_ARCH
    )


def _check_system_package(entry: dict, by_id: dict[str, dict]) -> None:
    """A .deb, and only a .deb, packages another target's engine and has no feed entry.

    apt owns its files, so it never installs an update itself; it learns about new
    versions from the signed `native` entry of the target whose worker it ships.
    """
    is_deb = entry["update"]["kind"] == "deb"
    base_id = entry.get("engine_target")
    has_feed_entry = entry.get("feed", True)
    if is_deb != (base_id is not None) or has_feed_entry is not (not is_deb):
        raise ValueError(
            f"{entry['id']}: a deb package, and only it, reuses another target's engine "
            "(engine_target) and has no feed entry (feed: false)"
        )
    if not is_deb:
        return
    base = by_id.get(base_id)
    if (
        base is None
        or base.get("engine_target")
        or base["update"] != {"backend": entry["update"]["backend"], "kind": "native"}
        or any(base[key] != entry[key] for key in ("platform", "architecture", "backend", "index"))
    ):
        raise ValueError(
            f"{entry['id']} must reuse the engine of a native target with the same platform, "
            "architecture and backend"
        )


def targets() -> list[dict]:
    data = json.loads(REGISTRY.read_text(encoding="utf-8"))
    entries = data["targets"]
    if data.get("schema_version") != 1 or len({x["id"] for x in entries}) != len(entries):
        raise ValueError("invalid or duplicate release target IDs")
    for entry in entries:
        if not _valid_update(entry):
            raise ValueError(f"{entry['id']} has no valid update identity (backend, kind)")
        # A portable zip (scripts/make_portable_zip.py) holds an edition that updates itself
        # when installed; it is no update kind of its own and has no feed entry: a portable
        # copy reads its edition's `native` entry and only reports new versions. The update
        # kind `portable` (the unpacked Linux host) is another thing.
        if "portable_zip" in entry and (
            entry["portable_zip"] is not True or entry["update"]["kind"] != "native"
        ):
            raise ValueError(f"{entry['id']}: only a native edition has a portable zip (true)")
        if "labs" in entry and entry["labs"] is not True:
            raise ValueError(f"{entry['id']}: labs marker must be true when present")
        if "tier" in entry and entry["tier"] not in TIERS:
            raise ValueError(f"{entry['id']}: tier must be 'A' or 'B'")
        # Words the download carries until its packaged app has run on the real hardware
        # (docs/releasing.md, "Intel Mac label"). Only a Labs download ships that way.
        if "hardware_note" in entry and (
            not isinstance(entry["hardware_note"], str)
            or not entry["hardware_note"].strip()
            or entry.get("tier") != "B"
        ):
            raise ValueError(
                f"{entry['id']}: hardware_note must be a non-empty text on a Tier B target"
            )
        expected_signing = SIGNING_BY_PLATFORM.get(entry.get("platform"))
        if entry.get("signing") != expected_signing:
            raise ValueError(
                f"{entry['id']}: signing must be {expected_signing!r} for platform "
                f"{entry.get('platform')!r}, not {entry.get('signing')!r}"
            )
    by_id = {entry["id"]: entry for entry in entries}
    for entry in entries:
        _check_system_package(entry, by_id)
        # previous_release_files.py: a new edition's review_on_new diff starts from the list of
        # a published edition of the same platform that ships the shared files.
        baseline = by_id.get(entry.get("review_baseline", entry["id"]))
        if "review_baseline" in entry and (
            baseline is None
            or baseline is entry
            or "review_baseline" in baseline
            or baseline.get("engine_target")
            or any(baseline[key] != entry[key] for key in ("platform", "architecture"))
        ):
            raise ValueError(
                f"{entry['id']}: review_baseline must name another native target of the same "
                "platform and architecture without a review_baseline of its own"
            )
    keys = [platform_key(entry) for entry in entries]
    if len(set(keys)) != len(keys):
        raise ValueError("two release targets share an update platform key")
    return entries


def target_tier(entry: dict) -> str:
    """Release tier of a target: 'A' (required, default) or 'B' (Labs, optional)."""
    tier = entry.get("tier", "A")
    if tier not in TIERS:
        raise ValueError(f"{entry.get('id', '<unknown>')}: tier must be 'A' or 'B'")
    return tier


def required_targets() -> list[dict]:
    """Tier A targets: every release and hotfix must include them."""
    return [entry for entry in targets() if target_tier(entry) == "A"]


def optional_targets() -> list[dict]:
    """Tier B (Labs) targets: best-effort availability, never blocking a release."""
    return [entry for entry in targets() if target_tier(entry) == "B"]


def feed_targets() -> list[dict]:
    """The targets with their own signed feed entry: every one but the .deb."""
    return [entry for entry in targets() if entry.get("feed", True)]


def required_feed_targets() -> list[dict]:
    """Tier A targets that must appear in every signed update feed."""
    return [entry for entry in feed_targets() if target_tier(entry) == "A"]


def optional_feed_targets() -> list[dict]:
    """Tier B (Labs) targets allowed to appear optionally in a signed update feed."""
    return [entry for entry in feed_targets() if target_tier(entry) == "B"]


def target(target_id: str) -> dict:
    for entry in targets():
        if entry["id"] == target_id:
            return entry
    raise ValueError(f"unknown release target {target_id!r}")


def platform_key(entry: dict) -> str:
    """The feed's platform key for this edition, as the installed app looks it up."""
    update = entry["update"]
    return "-".join(
        (
            UPDATE_OS[entry["platform"]],
            UPDATE_ARCH[entry["architecture"]],
            update["backend"],
            update["kind"],
        )
    )


def _path_sort_key(file: Path, root: Path) -> tuple[str, ...]:
    return tuple(file.relative_to(root).as_posix().split("/"))


def engine_id(entry: dict, commit: str, *, root: Path = ROOT) -> str:
    """Identity of the engine recipe, independent of the app version/release commit.

    Hash sorted paths and content digests, with text line endings normalized. The
    local package version is informational; the worker protocol governs compatibility.
    Keep this input list in step with the worker spec and the locked build recipe.
    A .deb ships its engine target's worker, so it has that target's engine id.
    """
    if entry.get("engine_target"):
        entry = target(entry["engine_target"])
    if not COMMIT_RE.fullmatch(commit):
        raise ValueError(f"release commit must be a full lowercase SHA, not {commit!r}")
    inputs = [
        root / "src/localsr",
        root / "packaging/tauri_worker.spec",
        root / "packaging/worker_entrypoint.py",
        root / "packaging/hooks",
        root / "packaging/ffmpeg",
        root / "packaging/nvidia",
        root / "packaging/macos/worker-entitlements.plist",
        root / "packaging/macos/media-helper",
        root / "requirements/build-tools.txt",
        root / "scripts/backend_wheelhouse.py",
        root / "scripts/build_tauri_preview.py",
        # Scripts the worker build runs; they pick the native executables it bundles.
        root / "scripts/build_edit_runtime.py",
        # The editing runtime's source patch (and the media runtime's).
        root / "packaging/patches",
        root / "scripts/build_media_helper.py",
        root / "scripts/build_source_bundle.py",
        root / "scripts/thin_macho_binaries.py",
        root / "scripts/collapse_engine_links.py",
        root / "scripts/collect_xpu_runtime.py",
        root / "scripts/collect_win_rocm_runtime.py",
        root / "scripts/filter_macho_architecture.py",
    ]
    lock = root / "requirements/locks" / f"{entry['id']}.txt"
    uses_uv_lock = entry["platform"] == "macos" and entry["architecture"] == "arm64"
    inputs.append(root / "uv.lock" if uses_uv_lock else lock)
    if not uses_uv_lock and not lock.is_file():
        raise ValueError(f"missing engine dependency lock: {lock}")
    missing = [path for path in inputs if not path.exists()]
    if missing:
        raise ValueError(f"missing engine input: {missing[0].relative_to(root).as_posix()}")
    paths = sorted(
        {
            file
            for path in inputs
            for file in (path.rglob("*") if path.is_dir() else [path])
            # Hidden files (Finder, build tools) are not recipe content.
            if file.is_file()
            and "__pycache__" not in file.parts
            and file.suffix != ".pyc"
            and not any(part.startswith(".") for part in file.relative_to(root).parts)
        },
        key=lambda file: _path_sort_key(file, root),
    )
    records = []
    for path in paths:
        name = path.relative_to(root).as_posix()
        data = path.read_bytes()
        if b"\0" not in data:
            # Text, whatever its suffix, hashes the same with Windows or Unix line endings.
            data = data.replace(b"\r\n", b"\n")
        if name == "src/localsr/__init__.py":
            data = b"\n".join(
                line for line in data.splitlines() if not line.lstrip().startswith(b"#")
            )
            data = re.sub(rb'(?m)^__version__ = "[^"\n]*"$', b'__version__ = "<app-version>"', data)
        elif name == "uv.lock":
            document = tomllib.loads(data.decode())
            for package in document.get("package", []):
                if package["name"] == "localsr":
                    package["version"] = "<app-version>"
            data = json.dumps(document, sort_keys=True, default=str).encode()
        records.append([name, hashlib.sha256(data).hexdigest()])
    digest = hashlib.sha256(
        json.dumps([ENGINE_ID_SCHEME, records], separators=(",", ":")).encode()
    ).hexdigest()
    return f"{entry['id']}-{digest}"


def expected_update_identity(entry: dict, commit: str) -> dict[str, object]:
    """What the installed host's headless smoke report says about its update identity."""
    return {
        "enabled": True,
        "target": platform_key(entry),
        "backend": entry["update"]["backend"],
        "kind": entry["update"]["kind"],
        "engine_id": engine_id(entry, commit),
    }


def update_environment(target_id: str, commit: str, root: Path = ROOT) -> dict[str, str]:
    """The compile-time variables that give a build its updater key and feed target."""
    entry = target(target_id)
    key = (root / PUBLIC_KEY.relative_to(ROOT)).read_text(encoding="utf-8").strip()
    if not key or any(character.isspace() for character in key):
        raise ValueError("the updater public key must be one base64 line")
    env = {
        "LOCALSR_UPDATE_PUBLIC_KEY": key,
        "LOCALSR_UPDATE_BACKEND": entry["update"]["backend"],
        "LOCALSR_UPDATE_KIND": entry["update"]["kind"],
        "LOCALSR_ENGINE_ID": engine_id(entry, commit, root=root),
    }
    if entry.get("labs") or target_tier(entry) == "B":
        env["LOCALSR_BUILD_LABS"] = "1"
    return env


def update_files(entry: dict, release_version: str) -> dict[str, str]:
    """Public names of an edition's package, its updater file and its engine package."""
    package = f"LocalSR-v{release_version}-{entry['suffix']}"
    stem = package.rsplit(".", 1)[0]
    return {
        "package": package,
        # macOS updates from the app archive; NSIS installers and AppImages update themselves.
        "update_package": f"{stem}.app.tar.gz" if entry["platform"] == "macos" else package,
        "engine_prefix": f"{stem}.engine.tar.gz",
        "engine_manifest": f"{stem}.engine-payload.json",
        # The same engine package described the way every updater since 0.4.0 reads it;
        # the feed names this one (prepare_engine_payload.legacy_update_manifest).
        "engine_update_manifest": f"{stem}.engine-update.json",
        # Every file the engine package unpacks, signed: what the app checks an installed
        # engine against (prepare_engine_payload.engine_files_document).
        "engine_files": f"{stem}.engine-files.json",
        # Optional step-1 content-defined chunk store for delta engine updates.
        "engine_chunks": f"{stem}.engine-chunks.json.zst",
        "engine_chunks_pack_prefix": f"{stem}.engine-chunks.pack-",
        # Optional step-2 content-defined chunk store for macOS .app bundle delta updates.
        **(
            {
                "app_chunks": f"{stem}.app-chunks.json.zst",
                "app_chunks_pack_prefix": f"{stem}.app-chunks.pack-",
            }
            if entry["platform"] == "macos"
            else {}
        ),
        "payload_backend": entry["update"]["backend"].upper(),
        "worker": "localsr-worker.exe" if entry["platform"] == "windows" else "localsr-worker",
        # The portable zip of the edition, when it has one; not an updater file.
        **({"portable_zip": f"{stem}-portable.zip"} if entry.get("portable_zip") else {}),
    }


# The Radeon cards of the Windows ROCm edition's GPU targets (src/localsr/core/windows_rocm.py):
# RDNA2 gfx1030 (RX 6800, 6800 XT, 6900 XT, 6950 XT), RDNA3 gfx1100-gfx1102, RDNA4 gfx1200-gfx1201.
WINDOWS_ROCM_CARDS = "AMD Radeon RX 6800 / 6900, RX 7000 or RX 9000 with ROCm"


def download_table(release_version: str) -> str:
    """The release download choices, using the registered package suffixes."""
    entries = {entry["id"]: entry for entry in targets()}

    def package(target_id: str) -> str:
        return update_files(entries[target_id], release_version)["package"]

    def labelled(target_id: str) -> str:
        note = entries[target_id].get("hardware_note")
        return f"`{package(target_id)}`" + (f" ({note})" if note else "")

    # Releases from 0.7.0 publish each engine's signed file list; earlier ones have none.
    # Windows on ARM (Snapdragon QNN) is included when registered in targets().
    core = re.match(r"(\d+)\.(\d+)\.(\d+)", release_version)
    version_tuple = tuple(map(int, core.groups())) if core is not None else (0, 0, 0)
    listed = version_tuple >= (0, 7, 0)
    has_win_arm64 = version_tuple >= (0, 8, 0) and "windows-arm64-qnn" in entries
    has_linux_xpu = version_tuple >= (0, 8, 0) and "linux-x86_64-xpu" in entries
    has_linux_cuda12 = version_tuple >= (0, 8, 0) and "linux-x86_64-cuda12-legacy" in entries
    has_windows_xpu = version_tuple >= (0, 8, 0) and "windows-x86_64-xpu" in entries
    has_macos_intel = version_tuple >= (0, 8, 0) and "macos-x86_64-cpu" in entries
    has_win_rocm = version_tuple >= (0, 8, 0) and "windows-x86_64-rocm" in entries
    main_rows = [
        ("Mac (M1 or newer)", f"`{package('macos-arm64-mps')}`"),
        ("Windows", f"`{package('windows-x86_64-cpu')}`"),
        *(
            [("Windows on ARM (Snapdragon, Labs)", f"`{package('windows-arm64-qnn')}`")]
            if has_win_arm64
            else []
        ),
        (
            "Linux",
            f"`{package('linux-x86_64-cpu')}`, or `{package('linux-x86_64-cpu-deb')}` "
            "on Ubuntu and Debian",
        ),
    ]
    offline_rows = [
        (
            "Windows, AMD or Intel graphics, or NVIDIA older than GTX 16 / RTX 20",
            f"`{package('windows-x86_64-directml')}`",
        ),
        (
            "Windows, NVIDIA",
            f"`{package('windows-x86_64-cuda')}` and all "
            f"`{update_files(entries['windows-x86_64-cuda'], release_version)['engine_prefix']}.part-*` files in the same folder",
        ),
        *(
            [
                (
                    f"Windows, {WINDOWS_ROCM_CARDS} (Labs)",
                    f"`{package('windows-x86_64-rocm')}` and all "
                    f"`{update_files(entries['windows-x86_64-rocm'], release_version)['engine_prefix']}.part-*` files in the same folder",
                )
            ]
            if has_win_rocm
            else []
        ),
        *(
            [
                (
                    "Windows, Intel Arc or Core Ultra (Labs)",
                    f"`{package('windows-x86_64-xpu')}` and all "
                    f"`{update_files(entries['windows-x86_64-xpu'], release_version)['engine_prefix']}.part-*` files in the same folder",
                )
            ]
            if has_windows_xpu
            else []
        ),
        ("Linux, AMD", f"all `{package('linux-x86_64-rocm')}.part-*` files, joined"),
        ("Linux, NVIDIA", f"all `{package('linux-x86_64-cuda')}.part-*` files, joined"),
        *(
            [
                (
                    "Linux, NVIDIA GTX 10 series, Tesla P100, V100 or Titan V (Pascal and Volta, Labs)",
                    f"`{package('linux-x86_64-cuda12-legacy')}` (or all `.part-*` files, joined)",
                )
            ]
            if has_linux_cuda12
            else []
        ),
        *(
            [
                (
                    "Linux, Intel Arc or Core Ultra (Labs)",
                    f"`{package('linux-x86_64-xpu')}` (or all `.part-*` files, joined)",
                )
            ]
            if has_linux_xpu
            else []
        ),
        *(
            [
                (
                    "Mac, Intel (legacy, Labs)",
                    labelled("macos-x86_64-cpu"),
                )
            ]
            if has_macos_intel
            else []
        ),
    ]
    file_list = "its `*.engine-files.json` file list, " if listed else ""
    engine_files = (
        "- `*.engine-payload.json`, `*.engine-update.json`, `*.engine-files.json` and "
        "`*.engine.tar.gz.part-*`: the GPU engines that the app downloads by itself.\n"
        if listed
        else "- `*.engine-payload.json`, `*.engine-update.json` and `*.engine.tar.gz.part-*`: "
        "the GPU engines that the app downloads by itself.\n"
    )
    return (
        "## Which file do I need?\n\n"
        + "Download one file for your computer; it is all you need. The Mac version includes "
        + "everything. On Windows and Linux, LocalSR checks your graphics card when it first "
        + "starts and offers the faster engine for it (NVIDIA CUDA, DirectML for AMD and Intel "
        + "graphics on Windows, AMD ROCm on Linux), then downloads and installs that engine "
        + "itself.\n\n"
        + "| Computer | Download |\n|---|---|\n"
        + "".join(f"| {computer} | {download} |\n" for computer, download in main_rows)
        + "\n## Offline and advanced downloads\n\n"
        + "Only for a computer without internet access, or to install the GPU edition in one "
        + "go. Everyone else can skip this.\n\n"
        + "| Computer | Download |\n|---|---|\n"
        + "".join(f"| {computer} | {download} |\n" for computer, download in offline_rows)
        + "\nTo import an engine offline, put the matching `*.engine-payload.json` manifest, "
        + file_list
        + "all `.engine.tar.gz.part-*` files and their `.sig` signature files in one folder. "
        + "Open **Settings › Performance**, choose **Change…** beside **Engine**, then choose "
        + "**Import engine from file…** and select `*.engine-payload.json`.\n"
        + portable_section(entries, release_version)
        + "\n### What are all the other files?\n\n"
        + engine_files
        + "- `*.app.tar.gz` and `*.sig`: update files and their signatures, which the app "
        + "checks before it installs an update.\n"
        + "- `*.sha256` and `SHA256SUMS`: checksums to check a download by hand.\n"
        + "- `*source-and-notices.tar.gz`: the source code and licence notices for each "
        + "package.\n"
    )


def portable_section(entries: dict[str, dict], release_version: str) -> str:
    """The portable zips of the release text, in the download page's order. Releases
    before 0.7.0 have none."""
    core = re.match(r"(\d+)\.(\d+)\.(\d+)", release_version)
    version_tuple = tuple(map(int, core.groups())) if core is not None else (0, 0, 0)
    if version_tuple < (0, 7, 0):
        return ""
    rows = [
        ("Windows", "windows-x86_64-cpu", "downloads the engine for your graphics card"),
        (
            "Windows, AMD or Intel graphics, or NVIDIA older than GTX 16 / RTX 20",
            "windows-x86_64-directml",
            "the engine is inside",
        ),
        (
            "Windows, NVIDIA",
            "windows-x86_64-cuda",
            "downloads the CUDA engine, or imports a complete offline engine package",
        ),
        *(
            [
                (
                    f"Windows, {WINDOWS_ROCM_CARDS} (Labs)",
                    "windows-x86_64-rocm",
                    "downloads the ROCm engine, or imports a complete offline engine package",
                ),
                (
                    "Windows, Intel Arc or Core Ultra (Labs)",
                    "windows-x86_64-xpu",
                    "downloads the Intel XPU engine, or imports a complete offline engine package",
                ),
                ("Windows on ARM (Snapdragon, Labs)", "windows-arm64-qnn", "the engine is inside"),
            ]
            if version_tuple >= (0, 8, 0)
            else []
        ),
        ("Linux", "linux-x86_64-cpu", "downloads the CUDA or ROCm engine"),
        ("Mac (M1 or newer)", "macos-arm64-mps", "the engine is inside"),
    ]
    listed = [
        (computer, update_files(entries[target_id], release_version).get("portable_zip"), note)
        for computer, target_id, note in rows
        if target_id in entries
    ]
    listed = [row for row in listed if row[1]]
    if not listed:
        return ""
    return (
        "\n## Portable version\n\n"
        + "A zip that runs from its own folder, also from a USB stick (exFAT or NTFS). LocalSR "
        + "keeps its settings, queue, models and engines in the folder `LocalSR-Data` beside "
        + "the app. It does not update itself: unpack the new zip and move `LocalSR-Data` into "
        + "it.\n\n"
        + "| Computer | Download | Engine |\n|---|---|---|\n"
        + "".join(f"| {computer} | `{name}` | {note} |\n" for computer, name, note in listed)
    )


def version(root: Path = ROOT) -> str:
    with (root / "pyproject.toml").open("rb") as stream:
        return tomllib.load(stream)["project"]["version"]


def protocol_version(root: Path = ROOT) -> int:
    source = (root / "desktop/src-tauri/src/types.rs").read_text(encoding="utf-8")
    match = re.search(r"pub const PROTOCOL_VERSION: u32 = (\d+);", source)
    if not match:
        raise ValueError("the worker protocol version is missing from types.rs")
    return int(match.group(1))


def artifact_entries(release_version: str) -> list[dict]:
    return [
        {
            "id": target["id"],
            "filename": f"LocalSR-v{release_version}-{target['suffix']}",
            "platform": target["platform"],
            "architecture": target["architecture"],
            "backend": target["backend"],
            "signing": target["signing"],
            "update_target": platform_key(target),
            **({"tier": "B", "optional": True} if target_tier(target) == "B" else {}),
            **({"labs": True} if target.get("labs") else {}),
            **({"external_engine": True} if target.get("external_engine") else {}),
            **(
                {"portable_zip": update_files(target, release_version)["portable_zip"]}
                if target.get("portable_zip")
                else {}
            ),
        }
        for target in targets()
    ]


def validate_manifest(manifest: dict) -> None:
    entries = manifest.get("artifacts")
    if not isinstance(entries, list) or not entries:
        raise ValueError("release manifest has no targets")
    expected = artifact_entries(str(manifest["version"]))
    if entries != expected:
        raise ValueError("release manifest must match every target in ci/tauri-targets.json")


def matrix(platform: str, release_version: str, *, tier: str | None = None) -> dict:
    if tier is not None and tier not in TIERS:
        raise ValueError(f"tier must be 'A' or 'B', not {tier!r}")
    return {
        "include": [
            target | {"pkg_name": f"LocalSR-v{release_version}-{target['suffix']}"}
            for target in targets()
            if target["platform"] == platform and (tier is None or target_tier(target) == tier)
        ]
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write-manifests", action="store_true")
    parser.add_argument("--github-output", type=Path)
    parser.add_argument("--platform", choices=("windows", "linux", "macos"))
    parser.add_argument("--tier", choices=("A", "B"))
    parser.add_argument(
        "--update-env",
        metavar="TARGET",
        help="Print the build identity of TARGET as NAME=VALUE lines for $GITHUB_ENV",
    )
    parser.add_argument("--commit", help="Release commit for --update-env")
    args = parser.parse_args()
    if args.update_env:
        if not args.commit:
            parser.error("--update-env requires --commit")
        for name, value in update_environment(args.update_env, args.commit).items():
            print(f"{name}={value}")
        return
    current = version()
    if args.write_manifests:
        data = {
            "schema_version": 1,
            "version": current,
            "artifacts": artifact_entries(current),
        }
        (ROOT / "ci" / "tauri-release-artifacts.json").write_text(
            json.dumps(data, indent=2) + "\n", encoding="utf-8", newline="\n"
        )
    if args.github_output:
        with args.github_output.open("a", encoding="utf-8") as stream:
            for platform in ("linux", "windows"):
                stream.write(f"{platform}={json.dumps(matrix(platform, current))}\n")
            stream.write(f"version={current}\n")
    if args.platform:
        print(json.dumps(matrix(args.platform, current, tier=args.tier)))


if __name__ == "__main__":
    main()
