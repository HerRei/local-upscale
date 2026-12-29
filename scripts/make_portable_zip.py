#!/usr/bin/env python3
"""Build, check and smoke-test the portable zips (#200).

A portable zip has one top folder that holds the app, the marker file that makes the copy
portable (desktop/src-tauri/src/portable_copy.rs, MARKER_FILE) and a short README. The
copy keeps its files in the folder LocalSR-Data beside the app.

  build  --target windows-x86_64-cpu --host localsr-next.exe [--engine DIR] --out DIR
  build  --target linux-x86_64-cpu --appimage LocalSR-...AppImage --out DIR
  build  --target macos-arm64-mps --app LocalSR.app --out DIR
  check  ZIP
  smoke  ZIP --report REPORT.json [--no-engine]

On Windows the folder holds LocalSR.exe with the resources the installer puts beside it
(engine/, LICENSE, LICENSE-EXCEPTIONS, THIRD_PARTY_NOTICES.md); the CUDA edition has no
engine/, whose 3.5 GB are over GitHub's 2 GB per file: that copy downloads or imports its
engine into LocalSR-Data like any other engine. On Linux it holds the AppImage, on macOS the signed
and stapled LocalSR.app, zipped with ditto so the bundle keeps its links and signature.
`smoke` unpacks the zip, runs the host's --headless-smoke-test from it and checks that the
data folder appeared beside the app and that nothing changed in the account's LocalSR
folders.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

sys.path.insert(0, str(Path(__file__).resolve().parent))

from release_targets import ROOT, target, update_files, version  # noqa: E402

MARKER_FILE = "LocalSR-portable.txt"
DATA_FOLDER = "LocalSR-Data"
README_FILE = "README-portable.txt"
WINDOWS_LICENCE_TERMS = ROOT / "packaging" / "windows" / "LICENSE-WINDOWS.txt"
# ZIP stores the Unix mode in the high 16 bits of the external attributes.
UNIX_MODE_SHIFT = 16

MARKER_TEXT = f"""This file makes this copy of LocalSR portable.

While it is here, LocalSR keeps its settings, recipes, queue, models, engines, logs and
caches in the folder {DATA_FOLDER} beside the app, and not in your user account.
Delete this file to make the copy an ordinary one: it then keeps its data in your user
account and no longer reads {DATA_FOLDER}.
"""

README_COMMON = f"""LocalSR, portable version

Start LocalSR from this folder. Keep its files together: the small file {MARKER_FILE}
is what makes the copy portable. LocalSR then keeps its settings, recipes, queue, models,
engines, logs and caches in the folder {DATA_FOLDER} beside the app. Your results are
saved where you choose. The system and the graphics driver can keep small caches of
their own.

The folder must be on a drive you can write to. On a USB stick, use exFAT or NTFS:
FAT32 cannot hold a file over 4 GB, and the models for Edit are larger.

Updates: LocalSR tells you when a new version is out and opens the download page.
Unpack the new zip, quit LocalSR, and move the folder {DATA_FOLDER} from the old folder
into the new one.

https://localsr.com/download/#portable
"""

README_PLATFORM = {
    "windows": "Windows: the app is not code-signed. When SmartScreen warns, choose More info,\n"
    "then Run anyway. Windows 10 and 11 include the WebView2 runtime LocalSR needs.\n\n"
    "Licence: LocalSR is free software under the GNU AGPL v3 (LICENSE, LICENSE-EXCEPTIONS);\n"
    "third-party components keep their own licences (THIRD_PARTY_NOTICES.md). Use of the\n"
    "Microsoft Visual C++ runtime files in the engine is subject to the terms in\n"
    "LICENSE-WINDOWS.txt, which apply only to those Microsoft files. By using LocalSR from\n"
    "this folder, or passing the folder on, you agree to them.\n",
    "linux": "Linux: make the AppImage executable if your unpacker did not:\n"
    "    chmod +x LocalSR-*.AppImage\n",
    "macos": "macOS: LocalSR finds this folder also when macOS first opens the app from a\n"
    "temporary place. It needs Apple Silicon and macOS 14 or later.\n",
}

README_NO_ENGINE = """
This edition carries no engine: the NVIDIA CUDA engine is larger than one download may
be. LocalSR downloads it into the data folder, or imports the engine files of the same
release that you put in one folder (Settings > Performance > Engine > Change... >
Import engine from file...).
"""


def zip_name(target_id: str, release_version: str) -> str:
    """The zip's public name: the edition's package name with -portable.zip as ending."""
    package = update_files(target(target_id), release_version)["package"]
    return package.rsplit(".", 1)[0] + "-portable.zip"


def readme(platform: str, engine_inside: bool) -> str:
    text = README_COMMON + "\n" + README_PLATFORM[platform]
    return text if engine_inside else text + README_NO_ENGINE


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(4 * 1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_checksum(path: Path) -> Path:
    checksum = path.with_name(path.name + ".sha256")
    checksum.write_text(f"{sha256(path)}  {path.name}\n", encoding="ascii", newline="\n")
    return checksum


def _copy(source: Path, destination: Path) -> None:
    if source.is_dir():
        shutil.copytree(source, destination, symlinks=False)
    else:
        shutil.copy2(source, destination)


def stage(
    platform: str,
    folder: Path,
    *,
    host: Path | None = None,
    engine: Path | None = None,
    appimage: Path | None = None,
    app: Path | None = None,
) -> bool:
    """Lay out the zip's top folder; return whether the app carries its engine."""
    folder.mkdir(parents=True)
    if platform == "windows":
        if host is None or not host.is_file():
            raise SystemExit(f"the Windows host is missing: {host}")
        shutil.copy2(host, folder / "LocalSR.exe")
        if engine is not None:
            if not (engine / "localsr-worker.exe").is_file():
                raise SystemExit(f"{engine} holds no localsr-worker.exe")
            _copy(engine, folder / "engine")
        for name in ("LICENSE", "LICENSE-EXCEPTIONS", "THIRD_PARTY_NOTICES.md"):
            _copy(ROOT / name, folder / name)
        _copy(
            ROOT / "packaging" / "third-party" / "RUST_CRATES_NOTICES.md",
            folder / "RUST_CRATES_NOTICES.md",
        )
        # The installers' licence page: also in every Windows zip, engine or not, because the
        # engine a zip without one downloads carries the same Microsoft runtime files.
        _copy(WINDOWS_LICENCE_TERMS, folder / WINDOWS_LICENCE_TERMS.name)
        engine_inside = engine is not None
    elif platform == "linux":
        if appimage is None or not appimage.is_file():
            raise SystemExit(f"the AppImage is missing: {appimage}")
        destination = folder / appimage.name
        shutil.copy2(appimage, destination)
        destination.chmod(destination.stat().st_mode | 0o755)
        engine_inside = True
    elif platform == "macos":
        if app is None or not (app / "Contents" / "Info.plist").is_file():
            raise SystemExit(f"not an app bundle: {app}")
        # ditto keeps the bundle's links, modes and extended attributes (the staple).
        subprocess.run(["ditto", str(app), str(folder / app.name)], check=True)
        engine_inside = True
    else:
        raise SystemExit(f"no portable zip for {platform}")
    (folder / MARKER_FILE).write_text(MARKER_TEXT, encoding="utf-8", newline="\n")
    (folder / README_FILE).write_text(
        readme(platform, engine_inside), encoding="utf-8", newline="\n"
    )
    return engine_inside


def zip_folder(folder: Path, archive: Path, platform: str) -> None:
    """Zip `folder` as the archive's one top folder, with the Unix modes of its files."""
    if archive.exists():
        archive.unlink()
    if platform == "macos":
        # As for notarization; plain entries only: the signature and the staple are files
        # in the bundle, and Finder metadata would only add "._" entries.
        subprocess.run(
            [
                "ditto",
                "-c",
                "-k",
                "--keepParent",
                "--norsrc",
                "--noextattr",
                "--noqtn",
                "--noacl",
                str(folder),
                str(archive),
            ],
            check=True,
        )
        return
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED, allowZip64=True) as output:
        for path in sorted(folder.rglob("*")):
            if path.is_symlink():
                raise SystemExit(f"a portable zip holds no links: {path}")
            name = PurePosixPath(folder.name, *path.relative_to(folder).parts).as_posix()
            if path.is_file() and name.endswith(".AppImage"):
                # The AppImage must unpack executable whatever system builds the zip.
                info = zipfile.ZipInfo.from_file(path, name)
                info.external_attr = (stat.S_IFREG | 0o755) << UNIX_MODE_SHIFT
                info.compress_type = zipfile.ZIP_DEFLATED
                with path.open("rb") as source, output.open(info, "w", force_zip64=True) as target:
                    shutil.copyfileobj(source, target, 1024 * 1024)
            else:
                output.write(path, name)


def check(archive: Path) -> dict:
    """Check the zip's shape: one top folder, the marker, the README, the app, safe names."""
    with zipfile.ZipFile(archive) as source:
        names = source.namelist()
        infos = source.infolist()
    if not names:
        raise SystemExit(f"{archive.name} is empty")
    tops = {PurePosixPath(name).parts[0] for name in names}
    if len(tops) != 1:
        raise SystemExit(f"{archive.name} must have one top folder, not {sorted(tops)}")
    top = tops.pop()
    for name in names:
        path = PurePosixPath(name)
        if path.is_absolute() or ".." in path.parts or "\\" in name:
            raise SystemExit(f"{archive.name} holds an unsafe name: {name}")
        if name.startswith("__MACOSX/") or "/._" in name:
            raise SystemExit(f"{archive.name} holds Finder metadata: {name}")
    files = set(names)
    for required in (MARKER_FILE, README_FILE):
        if f"{top}/{required}" not in files:
            raise SystemExit(f"{archive.name} has no {required} beside the app")
    apps = [
        name
        for name in names
        if name in {f"{top}/LocalSR.exe"}
        or (name.startswith(f"{top}/") and name.endswith(".AppImage") and name.count("/") == 1)
        or name == f"{top}/LocalSR.app/Contents/MacOS/localsr-next"
    ]
    if len(apps) != 1:
        raise SystemExit(f"{archive.name} must hold one app beside the marker, found {apps}")
    app = apps[0]
    if not app.endswith(".exe"):
        mode = next(info for info in infos if info.filename == app).external_attr >> 16
        if not mode & 0o111:
            raise SystemExit(f"{app} is not executable in {archive.name}")
    if any(name.startswith(f"{top}/{DATA_FOLDER}") for name in names):
        raise SystemExit(f"{archive.name} must not ship a {DATA_FOLDER} folder")
    if app.endswith(".exe") and f"{top}/{WINDOWS_LICENCE_TERMS.name}" not in files:
        raise SystemExit(f"{archive.name} has no {WINDOWS_LICENCE_TERMS.name} beside the app")
    return {
        "zip": archive.name,
        "top_folder": top,
        "app": app,
        "engine_inside": any(
            name.startswith(f"{top}/engine/")
            or name.startswith(f"{top}/LocalSR.app/Contents/Resources/engine/")
            for name in names
        )
        or app.endswith(".AppImage"),
        "files": len([info for info in infos if not info.is_dir()]),
    }


def account_folders() -> list[Path]:
    """The account's LocalSR folders an installed copy uses, which a portable one must not."""
    home = Path.home()
    if sys.platform == "win32":
        local = Path(os.environ.get("LOCALAPPDATA", home / "AppData" / "Local"))
        return [local / "LocalSR", local / "com.localsr.desktop.next"]
    if sys.platform == "darwin":
        library = home / "Library"
        return [library / "Application Support" / "LocalSR", library / "Caches" / "LocalSR"]
    data = Path(os.environ.get("XDG_DATA_HOME") or home / ".local" / "share")
    cache = Path(os.environ.get("XDG_CACHE_HOME") or home / ".cache")
    return [data / "LocalSR", cache / "LocalSR", data / "com.localsr.desktop.next"]


def listing(folders: list[Path]) -> dict[str, tuple[int, int]]:
    """Every file in `folders` with its size and modification time."""
    found: dict[str, tuple[int, int]] = {}
    for folder in folders:
        if not folder.exists():
            continue
        for path in [folder, *folder.rglob("*")]:
            try:
                info = path.lstat()
            except OSError:
                continue
            found[str(path)] = (info.st_size if path.is_file() else 0, info.st_mtime_ns)
    return found


def changes(before: dict[str, tuple[int, int]], after: dict[str, tuple[int, int]]) -> list[str]:
    added = sorted(set(after) - set(before))
    changed = sorted(path for path in set(after) & set(before) if after[path] != before[path])
    return [f"new: {path}" for path in added] + [f"changed: {path}" for path in changed]


def unpack(archive: Path, destination: Path) -> None:
    if sys.platform == "darwin":
        subprocess.run(["ditto", "-x", "-k", str(archive), str(destination)], check=True)
        return
    with zipfile.ZipFile(archive) as source:
        for info in source.infolist():
            source.extract(info, destination)
            mode = info.external_attr >> UNIX_MODE_SHIFT
            if mode and not info.is_dir() and os.name != "nt":
                (destination / info.filename).chmod(stat.S_IMODE(mode))


def same_folder(reported: str, expected: Path) -> bool:
    """Whether the host's folder is `expected`, however Windows spells either one.

    The host may report a verbatim path (\\\\?\\C:\\...), and a temporary folder may carry an
    8.3 short name (RUNNER~1); both resolve to the same long, case-folded path.
    """
    if not reported:
        return False
    for prefix in ("\\\\?\\UNC\\", "\\\\?\\"):
        if reported.startswith(prefix):
            reported = ("\\\\" if "UNC" in prefix else "") + reported[len(prefix) :]
            break
    left = os.path.normcase(os.path.realpath(reported))
    right = os.path.normcase(os.path.realpath(expected))
    return left == right


def smoke(archive: Path, report: Path, *, engine_expected: bool, timeout: float) -> dict:
    shape = check(archive)
    with tempfile.TemporaryDirectory(prefix="localsr-portable-smoke-") as temporary:
        root = Path(temporary)
        unpack(archive, root)
        folder = root / shape["top_folder"]
        data = folder / DATA_FOLDER
        env = dict(os.environ)
        host_report = root / "host-smoke.json"
        env["LOCALSR_SMOKE_REPORT"] = str(host_report)
        if shape["app"].endswith(".AppImage"):
            env["APPIMAGE_EXTRACT_AND_RUN"] = "1"
            env["TMPDIR"] = str(root / "appimage-runtime")
            Path(env["TMPDIR"]).mkdir()
        before = listing(account_folders())
        result = subprocess.run(
            [str(root / shape["app"]), "--headless-smoke-test"],
            env=env,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        after = listing(account_folders())
        written = changes(before, after)
        host = json.loads(host_report.read_text(encoding="utf-8")) if host_report.is_file() else {}
        portable = host.get("portable_copy") or {}
        failures = []
        if not data.is_dir():
            failures.append(f"{DATA_FOLDER} did not appear beside the app")
        if not same_folder(portable.get("data_directory", ""), data):
            failures.append(f"the host did not report {data} as its data folder: {portable}")
        if engine_expected and (result.returncode != 0 or host.get("worker") != "ready"):
            failures.append(f"the engine did not start (exit {result.returncode})")
        if not engine_expected and host.get("worker") == "ready":
            failures.append("an edition without an engine started one")
        if written:
            failures.append("the account's LocalSR folders changed: " + "; ".join(written[:20]))
        outcome = {
            **shape,
            "zip_sha256": sha256(archive),
            "passed": not failures,
            "failures": failures,
            "host": host,
            "data_folder_entries": sorted(path.name for path in data.iterdir())
            if data.is_dir()
            else [],
            "stdout_tail": result.stdout[-4000:],
            "stderr_tail": result.stderr[-4000:],
        }
    report.write_text(json.dumps(outcome, indent=2) + "\n", encoding="utf-8")
    if failures:
        raise SystemExit("portable smoke test failed: " + " | ".join(failures))
    return outcome


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build")
    build.add_argument("--target", required=True)
    build.add_argument("--out", type=Path, required=True)
    build.add_argument("--version", default=None)
    build.add_argument("--host", type=Path)
    build.add_argument("--engine", type=Path)
    build.add_argument("--appimage", type=Path)
    build.add_argument("--app", type=Path)
    checking = commands.add_parser("check")
    checking.add_argument("zip", type=Path)
    smoking = commands.add_parser("smoke")
    smoking.add_argument("zip", type=Path)
    smoking.add_argument("--report", type=Path, required=True)
    smoking.add_argument(
        "--no-engine", action="store_true", help="The edition carries no engine (CUDA)"
    )
    smoking.add_argument("--timeout", type=float, default=900)
    args = parser.parse_args()
    if args.command == "build":
        entry = target(args.target)
        if not entry.get("portable_zip"):
            raise SystemExit(f"{args.target} has no portable zip (ci/tauri-targets.json)")
        name = zip_name(args.target, args.version or version())
        args.out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="localsr-portable-", dir=args.out) as temporary:
            folder = Path(temporary) / (
                "LocalSR" if entry["platform"] == "windows" else name.removesuffix(".zip")
            )
            stage(
                entry["platform"],
                folder,
                host=args.host,
                engine=args.engine,
                appimage=args.appimage,
                app=args.app,
            )
            zip_folder(folder, args.out / name, entry["platform"])
        print(json.dumps(check(args.out / name)))
        write_checksum(args.out / name)
    elif args.command == "check":
        print(json.dumps(check(args.zip), indent=2))
    else:
        outcome = smoke(
            args.zip, args.report, engine_expected=not args.no_engine, timeout=args.timeout
        )
        print(json.dumps({key: outcome[key] for key in ("zip", "passed", "data_folder_entries")}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
