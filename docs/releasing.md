# Releasing

Current release: **v0.8.5-beta**; release candidate: **v0.8.6-beta** for macOS, Windows and Linux. Release notes live in
[`releases/`](releases/), one file per tag; that file is the GitHub release
body.

## Versions

One version string appears in `pyproject.toml`, `src/localsr/__init__.py`,
`desktop/package.json` and `package-lock.json`, `desktop/src-tauri/Cargo.toml`
and `Cargo.lock`, `desktop/src-tauri/tauri.conf.json`, `uv.lock`, the changelog
heading, the README, this page and `docs/releases/v<version>.md`.
`python scripts/check_release_version.py --tag v<version>` fails when any of them
disagree. For beta versions it also validates `ci/public-beta-release.json` and
the readiness register; `python scripts/check_beta_readiness.py
--require-beta-ready` reports the gates that are still open. Tags with a hyphen
(`-beta`) are published as normal releases, not prereleases, and the new release must
be marked **Latest**: the AppImage zsync update information and the app's fallback
update feed both read `releases/latest`, which skips prereleases. No script passes
`--prerelease`.

## Release train

Every 14 days `release-train.yml` opens a `Version X` PR made by
`scripts/bump_version.py` ([dependency-updates.md](dependency-updates.md) has the
rules). `bump_version.py X.Y.Z-beta` (or `--next`) does the same by hand. After the
packages are live, `bump_version.py --mark-published` clears the candidate markers.
Before publishing, use `python scripts/bump_version.py --published-notes` to prepare
the release body without the candidate notice.

Before building a candidate on the Mac:

1. Check out the merged commit exactly (`git switch --detach <sha>`); the Windows and
   Linux workflows get a tag or branch at that same commit (`--ref`). Check the built
   source commit and version before attaching anything.
2. Bring the release venv up to the merged dependencies:
   `uv pip install --python .venv/bin/python -e '.[video,face,package,macos-release]'
   --upgrade-package <each runtime package merged since the last release>`. Never
   upgrade `av` or `opencv*` this way: they are the licensing-clean builds from
   `packaging/ffmpeg/install_media_runtime.py`. When their pinned versions change,
   rerun that script. Either way `verify_codec_allowlist.py` must pass.
   The release venv is its own clean venv (`uv venv .venv` in the release worktree), never
   the shared development venv: that one has PyPI's `opencv-python-headless`, which bundles
   FFmpeg. See [Release venv](#release-venv) for the macOS minimum.
   `release_macos_beta.sh` checks the venv against `uv.lock` for these extras before it
   builds anything (`scripts/check_locked_environment.py`): every locked package at its
   version, nothing missing and nothing extra. The media runtime counts at its wheels' versions.
3. `release_macos_beta.sh` writes `mac-environment.txt` (the venv's `uv pip freeze`)
   next to the build. Diff it against the previous release's copy and put the diff
   in the release PR.

### Benchmark leaderboard

The app has a leaderboard only when the build sets `LOCALSR_LEADERBOARD_URL` (a compile-time
value read in `desktop/src-tauri/src/commands.rs`; it must be `https://`). Without it the
Benchmark panel shows no board and no *Share result* button. For a release with the board:

1. Deploy the service first (`packaging/hosting/leaderboard/README.md`: install, Caddy site
   block, DNS for the host name) and check `GET /v1/leaderboard` from outside.
2. Set `LOCALSR_LEADERBOARD_URL=https://leaderboard.localsr.com/v1/leaderboard` for every
   release build: in the macOS build shell, and as the repository variable of the same name
   for the Windows and Linux release workflows (`gh variable set LOCALSR_LEADERBOARD_URL`).
   Check one built app shows the board.
3. Add the leaderboard row to the site's privacy table and keep the README's
   "What leaves your computer" entry in step with what the app sends.

### Release venv

The app's minimum is macOS 14 (`LSMinimumSystemVersion`, set by `build_tauri_preview.py`),
but uv and pip install the newest wheel the release Mac accepts. On a Mac with macOS 26
that is `mlx` and `mlx-metal` for macOS 26, whose Metal library macOS 14 and 15 cannot
load: 0.6.0's engine stopped at start on those Macs
([#183](https://github.com/HerRei/local-upscale/issues/183)). Install packages with
platform-specific wheels for the minimum:

```
MACOSX_DEPLOYMENT_TARGET=14.0 uv pip install --python .venv/bin/python \
  --python-platform aarch64-apple-darwin -e '.[video,face,package,macos-release]'
```

`verify_macos_deployment.py` checks every Mach-O file and Metal library against the
minimum, in the venv before the build and in the app after it; `release_macos_beta.sh`
stops when one needs a newer macOS.

Both macOS release venvs (`.venv` on Apple silicon and `.venv-x86` for the Intel Mac
edition) use uv's managed CPython 3.11 (`python-build-standalone`), not a framework
Python. `uv` up to `0.13.14` installs `python-build-standalone` `20261201` (or earlier,
such as `20260901`), which links the standard-library C extensions into
`libpython3.11.dylib`; `uv` `0.13.16` and newer (including `0.14.0`) install
`20261215`, which builds the non-bootstrap standard-library extensions as
`python3.11/lib-dynload/*.cpython-311-darwin.so` while keeping `_ssl` and `_hashlib`
built into `libpython3.11.dylib` with one static OpenSSL 3.5 copy. Both layouts pass
`verify_shipped_binaries.py` (`cpython-stdlib-extensions-macos` in
`packaging/third-party/binaries.json`); do not use `uv 0.13.15` (`20261211`, where
`_ssl` and `_hashlib` were separate shared modules with duplicate OpenSSL state,
refused by the gate). Update an existing release venv in place with `uv pip install
--python .venv/bin/python` rather than `uv sync` or `uv pip sync`, which would replace
the licensing-clean `build/lgpl-media` PyAV and OpenCV wheels with PyPI's wheels.

## macOS beta

`scripts/release_macos_beta.sh` builds the app from a committed tree (the
packaging step also compiles `localsr-media` with `swiftc` into the engine
directory), signs it with the Developer ID identity, notarizes and staples the app and the DMG,
packages the update archive and the engine payload, assembles the corresponding
source, and writes `beta.json`, `release.json` and `SHA256SUMS` under
`build/release-<version>/`. It writes the update archive without AppleDouble
entries: the updater strips the bundle name from every path, so a hidden
`._LocalSR.app` entry becomes an empty path and the install fails.

PyInstaller links each library of a package from the top of the engine folder
(`libtorch_cpu.dylib` to `torch/lib/libtorch_cpu.dylib`). Tauri's bundler copies a link as a second
file, and the engine payload has to archive it as a regular file (every updater since 0.4.0
refuses another entry type), so the spec runs `scripts/collapse_engine_links.py` on macOS: it keeps
one real file at the top, turns its rpath around, signs it ad hoc again and fails the build if a
dependency stops resolving. `av/` and `cv2/` stay as they are because the codec policy judges
them by their package path. Never put a symlink in the engine folder that ships as a tar.

The disk image opens as one Finder window with LocalSR on the left, the
Applications shortcut on the right and an arrow between them.
`scripts/make_macos_dmg.py` builds it with dmgbuild (the `macos-release` extra:
`uv pip install --python .venv/bin/python 'dmgbuild>=1.6.7,<2'`); the layout
constants live there, and `packaging/macos/installer/build_background.py`
renders the 1x and 2x backgrounds from them. Re-render and commit the
backgrounds after changing the layout.

The script needs the media runtime's corresponding source in this checkout —
`build/lgpl-media/{dist,opencv}/corresponding-source` and the tarballs in
`build/extra-sources/` — and refuses to start without them, because they are
only used by the last step. A fresh worktree gets them by building the runtime
(`packaging/ffmpeg/install_media_runtime.py`) or by copying `build/lgpl-media`
and `build/extra-sources` from a worktree that already has them.

`LOCALSR_FEED_NOTES` sets the text the update dialog shows for this release;
without it the entry points at the release-notes page.

Never edit the script while it runs: bash reads it incrementally, so a changed
file resumes at the wrong offset.

After the build:

Public installers, source bundles and updater files use
`https://github.com/HerRei/local-upscale/releases/download/v<version>/`.

1. Create the **draft** GitHub release, then attach the DMG, the portable zip, update
   archive and its signature, engine payload and parts, source bundle, `.sha256` files and
   `SHA256SUMS`. Add the Windows and Linux entries and attach their packages and
   signatures ([Windows and Linux updates](#windows-and-linux-updates)).
2. Download the draft release's files and verify them with
   `shasum -a 256 -c SHA256SUMS`. Verify the full prepared release and signatures
   as described below before publishing.
3. Publish the release as **Latest** (not a prerelease) and check that
   `gh release list -R HerRei/local-upscale` shows it as Latest. Install the previous version on each platform and confirm
   that the update downloads, installs and relaunches on the new version.
   Then check the portable zips by hand ([Portable zips](#portable-zips)).
4. Copy `build/release-<version>/beta.json` to the website's `updates/beta.json`,
   update `release.json` and run `localsr/tools/sync_release.py` and
   `validate_site.py`, then publish. GitHub Pages caches the feed for ten minutes.
5. Attach the same feeds to the GitHub release. When localsr.com cannot be reached, the
   app reads its updates and the engine catalog from
   `https://github.com/HerRei/local-upscale/releases/latest/download/<channel>.json`,
   which is a 404 unless the release carries both files:
   `python scripts/attach_release_feeds.py --tag v<version> --beta
   build/release-<version>/beta.json --stable <website>/updates/stable.json`.
   It checks that the beta feed is this release's and signed and that the stable feed
   holds no prerelease, then uploads them as `beta.json` and `stable.json`
   (`--dry-run` prints the upload). `releases/latest` skips prereleases and drafts, so
   publish the release as the latest one (`gh release edit v<version> --latest`), not as
   a prerelease. Then `python scripts/attach_release_feeds.py --check --beta
   build/release-<version>/beta.json --stable <website>/updates/stable.json` must report
   both URLs OK: it downloads them from the fallback host and compares them byte for byte.

The release requires a Developer ID signing identity and notarization credentials.
The updater signing key is managed by `scripts/beta_update_signing.py`; see
[Updates](updates.md).

### Windows and Linux updates

Windows installers and Linux AppImages carry their update identity and update themselves
([Updates](updates.md)); its feed entry is written and signed on the Mac, after the
macOS build, from the workflow runs at the same commit:

1. Run both workflows with `release_tag` set to the draft release, then gather their files:
   `python scripts/fetch_release_platforms.py --tag v<version> --run <windows run> --run
   <linux run> --out build/release-<version>/platforms`. It downloads only the runs'
   `reports-<target>` artifacts (a few MB) and takes the packages, parts and engine packages
   from the draft release, checked against GitHub's digests, into one folder per target
   (`windows-x86_64-cpu`, …). The full run artifacts (about 45 GB) are no longer needed;
   `gh run download` still works as a fallback. Signing needs room for one more copy of the
   largest package.
2. `LOCALSR_REQUIRE_ENGINE_CHUNKS=1 python scripts/beta_update_signing.py platforms
   build/release-<version>/platforms --feed build/release-<version>/beta.json --commit <sha>`
   checks every package against its checksum file, its installed smoke report (version and
   update identity), its engine package (including that its `*.engine-files.json` lists
   exactly the files of its archive), and its complete engine chunk store
   (`*.engine-chunks.json.zst` and `*.engine-chunks.pack-*`, verified by the compiled
   `engine-chunks` binary), and signs nothing unless all of them pass. It
   then signs private copies of exactly those files with the Keychain key, adds the
   entries with their signed release statements next to the macOS entry, and prints
   the `.sig` files it wrote. The copies need room for the largest package once more.
3. Nothing is signed for the .deb: apt installs its updates. It reads the signed
   `linux-x86_64-cpu-native` entry to report a new version and the `native` engine
   entries to download GPU engines, so the feed has no entry for it.
4. `LOCALSR_REQUIRE_ENGINE_CHUNKS=1 LOCALSR_REQUIRE_APP_CHUNKS=1 python
   scripts/verify_prepared_release.py --feed build/release-<version>/beta.json
   --commit <sha> --files build/release-<version> --files
   build/release-<version>-x86_64 --files build/release-<version>/platforms`
   must pass: one entry per release
   target except the .deb, with its backend, kind, protocol, engine id, engine package and
   chunk store (`*.engine-chunks.json.zst` and `*.engine-chunks.pack-*`), and every
   statement and signature verified against the public key over the local files.
   `LOCALSR_REQUIRE_ENGINE_CHUNKS=1` requires a complete engine chunk store on every
   feed target and the compiled `engine-chunks` binary (always built by
   `release_macos_beta.sh` and CI); `LOCALSR_REQUIRE_APP_CHUNKS=1` requires the macOS
   `.app` bundle chunk store. With the binary present, the gate also runs the app's own
   Rust reader (`engine-chunks verify-app-archive`, `engine-chunks verify`, and
   `engine-chunks verify-app`) automatically on the Mac app archive, the Mac `.app`
   bundle chunk store, and every engine chunk store.
5. Attach the packages, their parts and engine packages from the same runs
   (`release_tag`, or `attach-release-assets.yml`; the engine file lists are among
   them), and upload the printed `.sig` files from the Mac to the release. The signatures cover the exact files of those
   runs; a rerun produces different files and needs new signatures.
6. Install the previous version on a Windows machine and from an AppImage on Linux
   and confirm that the update downloads, installs and relaunches, before the feed
   goes live.

## Windows and Linux packages

`windows-installers.yml` and `linux-appimages.yml` build the packages on
GitHub-hosted runners. Both start only by hand, at the release tag or commit
(`--ref`). Given `release_tag`, they attach the verified files to that existing
release (keeping the package and Linux stage run artifacts for 3 days, 7 days on the CPU
packages used by follow-up checks, and 14 days on `reports-*` and failure `logs-*`
artifacts); otherwise the package files stay run artifacts for 14 days (Linux stage
artifacts stay 3 days), and `attach-release-assets.yml` can copy one reviewed artifact
to a release later.
Each build gets its update identity from `scripts/release_targets.py --update-env`
and writes its schema 2 engine package (`<package>.engine-payload.json` with
`version`, `os`, `arch`, `protocol_version` and `engine_id`, plus its
`.engine.tar.gz.part-*` files) next to the package, its file list
(`<package>.engine-files.json`), its content-defined engine chunk store
(`<package>.engine-chunks.json.zst` and `<package>.engine-chunks.pack-*`, verified by
`engine-chunks verify`), and the update form of that
manifest (`<package>.engine-update.json`, see [Older releases](#older-releases));
the updater signatures are made on the Mac
([Windows and Linux updates](#windows-and-linux-updates)).

The CPU Linux job also builds `LocalSR-v<version>-Linux-CPU-amd64.deb` (package
`localsr`) from the same worker, with Tauri's deb bundler and the `deb` identity
(`release_targets.py --update-env linux-x86_64-cpu-deb`: the CPU engine id, kind
`deb`). The extracted package gets the AppImage's codec, NVIDIA, glibc 2.35 and
source bundle checks (`LocalSR-v<version>-Linux-CPU-deb-source-and-notices.tar.gz`),
and `verify_deb_dependencies.py` checks that every system library it links comes
with its Depends: Tauri adds WebKitGTK 4.1 and GTK 3, `tauri.conf.json` adds
`libc6 (>= 2.35)` and the OpenCL loader that the AppImage bundles. The smoke test
installs it with `sudo apt-get install`, starts the installed host headless, removes
it with `sudo apt-get remove` and fails if a file it installed is left. The .deb and
its checksum are attached with the AppImages; it is never split, it has no updater
file or engine package, and the feed has no entry for it.

### WebKitGTK in the AppImages

Ubuntu 22.04's WebKitGTK (2.50.4) gets no more security updates, so the AppImages
bundle the upstream release pinned in `packaging/linux/webkitgtk.json` (version,
SHA-256 from `webkitgtk.org/releases`, CMake options, patches). The `webkitgtk` job
builds it on Ubuntu 22.04 with gcc-12 (`scripts/build_webkitgtk.sh build`, about two
hours cold on a hosted runner; cached by the pin and the patches, so later runs on the
same branch take seconds) and every AppImage job installs it over 22.04's packages,
which it removes first (`build_webkitgtk.sh install`), so no dpkg package can claim the
files. `check-appdir` proves by GNU build-id that the AppImage carries that build, the
smoke report's `webview_version` must equal the pin and its `webview_library` must lie
inside the AppImage, and the source bundle gets the tarball, patches, build script and
licence texts under `extra-sources/webkitgtk/`. The `.deb` keeps depending on the
system's WebKitGTK: the CPU job puts 22.04's packages back (`build_webkitgtk.sh
restore`) before it builds the `.deb`, whose host must import no `webkit_`/`jsc_`
function 22.04's library lacks (`check-symbols`), and its smoke report must show the
system version. The CPU job also starts the AppImage under Xvfb
(`probe_appimage_webkit.py`): the web process and the libraries must come from the
AppImage, and a dropped `javascript:` URI must not run.

To take a new WebKitGTK release (webkitgtk.org publishes a security advisory every month
or two): set `version`, `url` and `sha256` from the release's `.sums` file, check that
the patches still apply, and run `linux-appimages.yml` on the branch; a pin change
rebuilds it once. Bump `recipe` when a change to the build script itself must rebuild.

### Windows

`packaging/windows/installer.nsi` keeps NSIS `System.dll` usage at or below the `v0.8.3-beta`
baseline (`289` `System::` lines and `233` `System::Call` lines): large dynamic Win32 registry and
ACL loops inside an unsigned NSIS stub trigger Microsoft Defender's `Trojan:Win32/Wacatac.B!ml`
machine-learning heuristic on download ([#348](https://github.com/HerRei/local-upscale/issues/348)).
Put non-trivial Windows install, file-association, and uninstall recovery logic into compiled Rust
inside `localsr-next.exe` (`desktop/src-tauri/src/windows_file_assoc.rs`) and call it from NSIS via
`nsExec::ExecToStack`. `scripts/verify_windows_nsis_file_associations.py` and
`tests/test_tauri_build_script.py` fail if `System::` or `System::Call` grows past the ceiling or
if NSIS calls `RegOpenKeyExW`, `RegCreateKeyExW`, `RegQueryValueExW`, `RegSetValueExW`,
`RegDeleteValueW`, `RegDeleteKey*`, `SHCopyKeyW`, or
`ConvertStringSecurityDescriptorToSecurityDescriptorW`. Every `windows-installers.yml` job also
runs `scripts/verify_windows_defender_scan.ps1` after updating Defender definitions and checking an
EICAR positive control: it writes an internet `Zone.Identifier` (`ZoneId=3`) stream onto copies of
the NSIS `.exe` installer, `localsr-next.exe`, and `uninstall.exe` and scans all three with
`MpCmdRun.exe -Scan -ScanType 3 -DisableRemediation` (`-RequireOperational` on release runs).

By hand on a Windows machine before publishing a Windows release:

1. Install the previous release (`0.6.4-beta`, including the CUDA edition) into a custom folder such as `D:\LocalSR` in per-user ("Just me") mode, and into an administrator-controlled folder (such as `C:\Program Files\LocalSR`, or a custom folder locked to Administrators) in per-machine ("Everyone on this computer") mode.
2. Run the in-app update from both copies (including the `0.6.4-beta` handoff with and without an apostrophe in an opened filename) and confirm it writes the new version into that exact folder rather than `C:\Users\<user>\AppData\Local\LocalSR`, records `.update-completed`, and launches the updated binary from that folder when finished. Also verify that an elevated All Users update refuses a user-writable custom folder.
3. Verify over-the-shoulder UAC: trigger an All Users update and an All Users uninstall from a non-admin account, approving UAC with a separate administrator account; confirm the administrator account's `%LOCALAPPDATA%\LocalSR`, `%APPDATA%`, HKCU Run/Explorer keys, and taskbar pins stay untouched.
4. Uninstall a non-elevated CurrentUser copy without ticking "Remove downloaded models and settings": confirm the install folder is gone, `%LOCALAPPDATA%\LocalSR` no longer contains `next\engines`, `next\updates`, `next\work`, `previews`, `sections`, `gpu-checks`, or transient update markers, and user `models`, configured `model_directory`, `settings.json`, `next\settings.json`, `next\queue.sqlite3`, and output folders remain untouched. Repeat while a second All Users copy is still installed and confirm the shared per-user profile is left intact.
5. Uninstall a non-elevated CurrentUser copy with "Remove downloaded models and settings" ticked and confirm `%LOCALAPPDATA%\LocalSR` is removed while configured output and model folders remain untouched. Confirm an All Users (or elevated) uninstall hides the checkbox and leaves user profiles untouched.

### Portable zips

Every edition with `"portable_zip": true` in `ci/tauri-targets.json` (Windows CPU, DirectML
and CUDA, Linux CPU, macOS) also gets `<package stem>-portable.zip`, built by
`scripts/make_portable_zip.py` in the same job as its package: one top folder with the app,
`LocalSR-portable.txt` (the marker that makes the copy portable) and `README-portable.txt`.
On Windows that is `LocalSR.exe` with the installer's resources (`engine/`, `LICENSE`,
`LICENSE-EXCEPTIONS`, `THIRD_PARTY_NOTICES.md`); the CUDA zip holds no engine, which is over GitHub's 2 GB per
file, and that copy downloads or imports its engine into `LocalSR-Data`. On Linux it is
the CPU AppImage (the CUDA and ROCm AppImages are over the limit; the CPU copy downloads
their engines). On macOS it is the stapled `LocalSR.app`, zipped with `ditto` and
notarized by `release_macos_beta.sh`. Each zip gets its `.sha256`; it is no updater file
and has no feed entry or updater signature, because a portable copy never replaces
itself ([Updates](updates.md#portable-copies)). `make_portable_zip.py smoke` unpacks the
zip, runs `--headless-smoke-test` from it and fails unless `LocalSR-Data` appears beside
the app and nothing changes in the account's LocalSR folders.

By hand, on release day, with the published files:

1. macOS: download the portable zip in Safari, open it with Archive Utility in Downloads,
   and open LocalSR there without moving it (macOS runs it translocated). Confirm that
   `LocalSR-Data` appears beside `LocalSR.app` in Downloads, the About panel's first line
   says `Portable copy`, and nothing in `~/Library/Application Support/LocalSR` changes
   (`ls -lR` before and after).
2. Windows: unpack the CPU zip on a USB stick, start `LocalSR.exe`, and confirm
   `LocalSR-Data` beside it and no change in `%LOCALAPPDATA%\LocalSR`. Start `LocalSR.exe`
   from inside the zip without unpacking: `Unpack the zip first` appears.
3. Linux: unpack the CPU zip, start the AppImage, and confirm `LocalSR-Data` beside it.
4. On each: make the folder read-only (`chmod -R a-w`, or the stick's switch) and start
   it: `LocalSR cannot write to its folder` appears, and nothing is written anywhere.

### Targets

| Platform | Engines | Runtime |
| --- | --- | --- |
| macOS, Apple Silicon | MPS | Torch 2.15 with TorchVision 0.29.2, built and signed on a Mac with `release_macos_beta.sh` |
| Windows 10/11, x86-64 | CPU, CUDA, DirectML | Torch 2.15 with TorchVision 0.29.2. CUDA 13.2 ships through verified engine payloads. DirectML uses ONNX Runtime with CPU Torch. |
| Linux, x86-64 | CPU, CUDA, AMD ROCm | CPU and CUDA use Torch 2.15 with TorchVision 0.29.2. ROCm 7.2 uses Torch 2.13 and TorchVision 0.28. CPU also ships as a .deb for Ubuntu 22.04+ and Debian 12+. |

Five Tier B (Labs) targets ship as well (see below): Linux Intel XPU (`linux-x86_64-xpu`, Torch
2.15+xpu), Linux CUDA 12 (Legacy) for NVIDIA Pascal and Volta (`linux-x86_64-cuda12-legacy`, Torch
2.14.1+cu126, its NVSHMEM built by the `nvshmem-cu12` job), Windows AMD ROCm (`windows-x86_64-rocm`,
Torch 2.15.0+rocm10.2.0), Windows Intel XPU (`windows-x86_64-xpu`, Torch 2.15.0+xpu, no OpenVINO),
both Windows ones with ONNX Runtime DirectML as their fallback, and Intel Mac (`macos-x86_64-cpu`,
CPU, Torch 2.2.2, built by `release_macos_intel.sh`). To build only some Windows Labs targets,
dispatch `windows-installers.yml` with `labs_target=<id>[,<id>...]`: the Tier A installers are
skipped.
Windows ARM64 QNN is the only target under `withheld_targets`; see
[media formats and licensing](licensing-media.md).

### Release tiers (A and B)

Each target in `ci/tauri-targets.json` has a `"tier"` (`"A"` by default, or `"B"` for Labs):

- **Tier A (required):** Every release and hotfix must build, pass all gates, sign, and include
  every Tier A target. A Tier A failure blocks attaching and publishing the release.
- **Tier B (Labs, optional):** Best-effort availability targets (such as Linux Intel XPU, Linux
  CUDA 12 Legacy, Intel Mac, or Windows ARM when enabled). They are marked `"tier": "B"` in `ci/tauri-targets.json`
  and `"optional": true` in `ci/tauri-release-artifacts.json`.
  - **Isolated CI:** Tier B targets run in separate workflow jobs (`appimage-labs` /
    `attach-labs` in `linux-appimages.yml`, `installer-labs` / `attach-labs` in
    `windows-installers.yml`, and the optional B-tier hook in `release_macos_beta.sh`) with
    `continue-on-error: true`, and are never in the `needs` of the Tier A `attach` jobs.
  - **Same compliance gates:** Codec allowlist, NVIDIA/vendor redistribution checks,
    corresponding source bundles, smoke reports, and update signing still apply to every Tier B
    build. A failed gate fails that Tier B job so nothing unverified is attached, while the
    Tier A release run stays green.
  - **Hotfixes:** Dispatch the Linux and Windows workflows with `labs=false` (and set
    `LOCALSR_SKIP_LABS=1` for `release_macos_beta.sh`) to skip Tier B builds completely.
  - **Verification and late publishing:** `verify_prepared_release.py` and
    `beta_update_signing.py platforms` require all Tier A targets and allow any subset of Tier B
    targets. A Tier B build can be attached and merged into an existing release feed later with
    `beta_update_signing.py platforms` without re-downloading or altering Tier A entries.
  - **In-app updates:** If a newer release omits a Tier B edition, installed copies of that
    edition show that the build for their edition is not ready yet (rather than reporting the
    update server unreachable) and keep checking on later launches.

`ci/tauri-release-artifacts.json`, written by `scripts/release_targets.py
--write-manifests`, must match the registry exactly. `requirements/locks/` holds
the reviewed Windows and Linux dependency locks with hashes; refresh them with
`scripts/lock_backend_requirements.py` and uv 0.12.8. Builders install offline
from verified wheelhouses prepared by `backend_wheelhouse.py`.

### Intel Mac label

Until its packaged app has run on an Intel Mac, the Intel Mac download says "not yet run on
an Intel Mac": `hardware_note` on `macos-x86_64-cpu` in `ci/tauri-targets.json` puts it in
the release notes table (`release_targets.py download_table`), and the docs that describe the
download repeat it. The `intel-mac-app` job of `.github/workflows/intel-mac-smoke.yml` is that
run: on GitHub's Intel Mac runner it builds the x86_64 app and DMG the way
`release_macos_intel.sh` does (unsigned), mounts the DMG and runs
`scripts/smoke_intel_mac_app.py` (x86_64 binaries on a CPU that is not translating, the host's
headless smoke, a photo and two video jobs through the frozen worker, one of them encoded by
`localsr-media`, and no Core ML, MLX or editing paths). It runs on every push to `release/**`
and to a `v*` tag, and by hand with `gh workflow run intel-mac-smoke.yml --ref <branch or tag>`
once the workflow is on `main`.

On release day, before publishing:

1. Open the `intel-mac-app` job's run for the release commit (`gh run list --workflow
   intel-mac-smoke.yml --commit <sha>`). Keep the label while it is red, missing or ran on
   another commit.
2. When it is green, delete `hardware_note` from `ci/tauri-targets.json`, then run
   `pytest tests/test_intel_mac_label.py`: it fails for every doc that still has the words.
   Remove them there (in `docs/releases/v<version>.md` too) and say instead that the packaged
   app ran on GitHub's Intel Mac runner, with the run's URL.

Windows CUDA's installer embeds its engine manifest; the Rust host verifies the
adjacent 1,900 MiB payload parts before extracting them into a staging directory
and promoting them atomically. AppImages larger than GitHub's 2 GB file limit
are published as 1,900 MiB parts with the checksum of the whole file.

### Gates

Every package is installed and its bundled host started in headless smoke mode,
which must complete the worker handshake with the expected backend
(`smoke_tauri_installer.py`). `verify_tauri_release_package.py` checks the file
format and architecture, `verify_codec_allowlist.py` the media runtime against
`packaging/ffmpeg/codec-policy.json`, `verify_nvidia_redistributables.py` the
NVIDIA files, and `pip check` the build environment. Every AppImage must also
need at most glibc 2.35 (`verify_appimage_libc.py`) and show its window without
network within 30 seconds (`verify_appimage_window.py`), as AppImageHub tests
it. They must not bundle ncurses, Wayland or driver libraries, which the host's
Mesa loads from the system (`verify_appimage_host_libraries.py`). Each package gets its corresponding source bundle.

The installed host's smoke report must also show the edition's update identity
(`smoke_tauri_installer.py --update-target`), so a package built without its updater
key cannot reach a release.

Older releases must be able to update to this one, with their own code
(`upgrade_check.py`, see [Older releases](#older-releases)): in the Windows CUDA
and Linux CPU jobs and in `release_macos_beta.sh`. The Windows CPU and DirectML jobs
instead install the published 0.6.4, 0.7.0, 0.7.1 and 0.7.4 installers for one user, update them to
this release as the in-app updater does and uninstall them
(`smoke_tauri_installer.py --update-from`): exit 0, and only the user's own files left.

`scripts/check_desktop_architecture.py` fails when either workflow loses one of
these gates, its update identity or its engine package, starts on anything but a
manual run, or lets a job other than the attach job write to releases, and when
`release_macos_beta.sh` loses its signing, notarization or smoke tests.

### Older releases

Every installed release updates with the code it shipped, not with this release's.
On 2026-11-23 every 0.5.0 install refused the update to 0.5.2: the feed named a
schema 2 engine manifest, which the updaters of 0.4.0 and 0.5.0 reject, and no test
had run an older updater ([post-mortem](postmortems/2026-11-23-updates-from-0.5.0.md)).
So:

- The feed names `<package>.engine-update.json`: the engine manifest in the form every
  updater since 0.4.0 reads (exactly `schema_version` 1, `format`, `backend`,
  `file_count`, `unpacked_bytes` and `parts`). It is derived from the schema 2 manifest
  and signed with it; the version, platform and engine identity it leaves out are bound
  by the signed release statement. `verify_prepared_release.py` refuses a feed whose
  manifest an older updater would refuse. Never add a field to that form, to the
  release statement or to anything else an older updater parses strictly.
- The feed's engine object also names `files`, the signed engine file list
  ([Engine payloads](updates.md#engine-payloads)). The feed types of every updater since
  0.3.0 accept fields they do not know (`tests/test_tauri_release_tools.py` reads them
  from the release tags), so older updaters ignore it; this release's host fetches the
  list for an engine they installed.
- `scripts/upgrade_check.py` checks out representative updater-epoch boundary releases plus
  the two newest published releases from `OLDER_RELEASES` on Tier A CPU/Apple Silicon
  (`(oldest_eligible, newest_eligible)` on multi-GB GPU editions and Intel Mac; pass
  `--all-older-releases` or `LOCALSR_ALL_OLDER_RELEASES=1` for a full sweep), builds each
  tag's update code with `scripts/upgrade_check/old_release_probe.rs` injected and runs it on
  this release's engine package, signed with a disposable key: the contract check, the
  release statement and the engine installation. This release's host must then record
  that engine and start it. Run it locally with `--as-in-0.5.2` to see it fail the way
  0.5.2 did.
- After publishing, add the new tag to `OLDER_RELEASES` (and to `UPDATER_EPOCH_RELEASES`
  whenever the release changed non-test Rust updater, chunk, payload, manifest, storage,
  bundle-installer, verified-dir, disk/file-safety, or download modules in
  `desktop/src-tauri/src` matching `updates`, `engine_chunks`, `chunk`, `engine_files`,
  `engine_payload`, `engine_manager`, `update_storage`, `app_archive_engine`,
  `macos_bundle_installer`, `verified_dir`, `free_space`, `disk_room`, `regular_file`, or
  `downloads`; `tests/test_tauri_release_tools.py` enforces this). If a release changes the
  update functions the probe calls, give that release its own probe rather than dropping it.
- An update writes the new engine over the old one and leaves the files only the old
  engine had; 0.7.0's per-user uninstall of a copy updated from 0.6.4 stopped with exit 2
  on them. `packaging/windows/previous-engine-files.txt` lists every file an earlier
  Windows release placed in the engine folder, and the build writes the ones its own
  engine does not ship into the uninstaller, which removes them without following links
  and never removes a file the list does not name. After publishing, add the release's
  engine file lists (`scripts/previous_engine_files.py add`, see its docstring) and its
  tag to the Windows "Update from older releases" step.
- A change to the feed, the release statement, the engine manifest or the engine folder
  layout is reviewed for what every installed release will do with it.

### Signing

macOS: `release_macos_beta.sh` signs with the Developer ID identity, notarizes,
staples and checks the app and the disk image with Gatekeeper, and signs the
update archive with the updater key. The Windows and Linux updater files are signed
with the same key on the Mac (`beta_update_signing.py platforms`). No workflow uses
signing secrets.

Windows: the beta's direct installers are not Authenticode-signed until a
certificate is bought; the Microsoft Store package is signed by the Store.

Windows and Linux release assets attached by `windows-installers.yml`,
`linux-appimages.yml` and `attach-release-assets.yml` also receive Sigstore
build provenance attestations (`actions/attest-build-provenance`). Verify any
downloaded file with `gh attestation verify <file> --repo HerRei/local-upscale`.

### Failure recovery

- Transient failure, same commit: re-run the failed jobs.
- Fix requires a new commit: build every platform again from that commit.
- Never present binaries from an older commit as products of a newer one.

### Runners

Every workflow runs on GitHub-hosted runners; see
[ADR 0008](adr/0008-hosted-ci.md). The self-hosted release workflow, the runner
maintenance workflows and their provisioning were removed in 0.3.1.
