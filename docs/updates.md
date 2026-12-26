# Updates

## In the app

From 0.3.7, every direct download updates itself: the macOS apps (Apple Silicon and
Intel Labs), the Windows CPU, DirectML, CUDA, ROCm Labs and XPU Labs installers, and the Linux
CPU, CUDA, ROCm, Intel XPU Labs and CUDA 12 (Legacy) Labs AppImages. The Microsoft Store
edition receives application and engine updates from the Store; its in-app updater
is disabled.

**Check for Updates…** sits in the LocalSR menu on macOS and in the Help menu on
Windows and Linux. It opens Software Update: choose the Stable or Beta channel,
check for a compatible release, read its notes and total download size, download
it, and install and restart. The beta also checks its feed once at launch and shows
a notice when a newer build exists. **Check for updates when LocalSR starts** in
**Settings → Privacy & updates** turns that launch check off from the next launch
(setting `check_updates_at_launch`); asking with **Check for Updates…** still
works. App-wide preferences are saved on their own (`set_preference`); a full
settings save never overwrites them, so a window that has not caught up cannot
turn an opt-out back on. Downloads can run while jobs are
processing; installation waits until the queue, any cancellation and any model
download have finished, and the native host enforces that as well as the interface.

How the verified package is installed depends on the edition:

- **macOS:** the Tauri updater replaces the app bundle from the signed
  `.app.tar.gz`, then LocalSR restarts.
- **Windows:** the signed NSIS installer is the update. LocalSR checks that the
  install folder's volume has room, records the pending installation
  (`update-pending.json`), and the Tauri updater starts the installer in passive mode
  with `/UPDATE` and `/LOCALSR_ENGINE_MANAGED=1`; LocalSR exits and the installer
  starts it again. The next start confirms the installation when it runs the new
  version: only then are the version recorded in the profile backup and the downloads
  removed. If the old version starts instead, the installer failed or was cancelled,
  and the verified downloads stay for another try. With the managed flag the CUDA
  installer's NSIS hook skips its own engine installation from adjacent parts, since
  the update has already prepared its versioned engine, or the engine identity is
  unchanged. The hook keeps any existing `engine` in the install folder: the flag
  cannot prove ownership of that directory at the installer's chosen destination.
  This may retain a stale engine and use extra disk space. NSIS cannot roll back:
  an installer that fails halfway leaves a
  partly updated install folder. Settings, the queue and models are kept, and running
  the full installer from the website repairs it.
- **Linux AppImage:** the signed AppImage is the update. LocalSR replaces the file
  named by `APPIMAGE` itself, streaming from disk (the Tauri updater would read the
  whole AppImage into memory). Under a lock on the AppImage's folder it copies the
  download into a new file next to the AppImage and verifies that copy, keeps a hard
  link to the working image as the backup (or a complete, permission-preserving copy
  on filesystems without hard links), renames the copy over the AppImage, runs
  the new image's `--headless-smoke-test`, and renames the backup back if that check
  fails. The working image never leaves its name, and the running image stays mounted
  until the restart. A journal (`swap-journal.json` in the profile) names the backup
  and the copy until the new image is accepted. The profile journal is locked before
  reading or writing; different app folders sharing that profile cannot overwrite it.
  It is written first, marked `preparing`, so a crash while staging or copying only
  removes the partial files at the next start; it is rewritten with an atomic rename
  and directory sync to a restoring record only after a complete, synchronized
  backup exists. An accepted update removes the backup before the journal, so a crash
  in between keeps the new image and leaves no stray file. Under the same lock, `--headless-update-version`
  reads the version at the destination before staging, so a surviving older process
  cannot overwrite a newer installation with an intermediate signed release.
  A failure after replacement restores the backup. Every removal in the application's
  folder (backup, staged file) is synced before the journal that names it is removed,
  and a start that finds the journal removes only `<journal>.new-<uuid>` leftovers of
  its own, under the profile lock. A backup that is no longer a plain file is never
  renamed over the application.
  Malformed journals are quarantined once. A start after a crash rolls the swap
  back before it opens anything and starts the restored image, using the same
  systemd user-service restart path as a normal update. A copy that does not
  run from its AppImage (no `APPIMAGE`, or the host outside `APPDIR`) refuses the
  update, and the AppImage's folder must be writable.
- **Portable Linux host** (`portable` kind): see [Feed format](#feed-format). This update
  kind is unrelated to the portable copies below.
- **Portable copy** (a `-portable.zip`, or any direct build with `LocalSR-portable.txt`
  beside the app): never replaces itself. See [Portable copies](#portable-copies).
- **Debian package** (`deb` kind): apt owns the files under `/usr`, so the app never
  downloads or installs an app update (`download_update` and `install_update` refuse).
  It has no feed entry: a check reads and verifies the signed `native` entry of the
  same backend (`UpdateConfig::feed_config()`, `linux-x86_64-cpu-native`) and only
  reports the version, with the download page as its action
  (`managed_by_package_manager` in the status). Engine downloads read the `native`
  engine entries the same way and install into the app-data folder. The launch check,
  the count (`t=linux-x86_64-cpu-deb`) and the Help menu switches work as for an
  AppImage; the AppImage's applications-menu offer does not appear.

### Portable copies

A copy that finds the marker file `LocalSR-portable.txt` beside the app (beside
`LocalSR.exe`, the AppImage file, or `LocalSR.app`; `desktop/src-tauri/src/portable_copy.rs`)
keeps every file of its profile in `LocalSR-Data` beside the app. It is a state found at
start, not an update kind: its build identity, platform key and feed entry are those of its
edition (`windows-x86_64-cpu-native` and so on), and there are no feed entries for the zips.

The check reads and verifies the edition's signed `native` entry like an installed copy and
reports a newer version with stage `available`, size 0 and the message *This is a portable
copy of LocalSR. Download the new zip from the download page and move the folder
LocalSR-Data into it.* (`portable: true` in the status). `download_update` and
`install_update` refuse with the same message: the Windows installer would install a second
copy elsewhere, and a half-replaced folder on a stick has no installer to repair it. The
download button opens `https://localsr.com/download/#portable`. The launch check, the
channel, *Skip this version* and the count work as for an installed copy; the count names
the edition (`t=windows-x86_64-cpu-native`). Engine downloads and imports are no app update:
they install into `LocalSR-Data/next/engines` as anywhere. The first start of a new version
on a moved data folder backs up the profile, as every version change does
(`update_storage::before_version`).

A downloaded graphics engine belongs to the version that downloaded it; an in-app update
brings the matching one along. A portable copy notes, at the first start of a new version
on a data folder another version used (`update_storage::from_other_version`), the kind of
the active downloaded graphics engine (`cuda`, `cuda12`, `rocm`, `directml`, `xpu`) in
`LocalSR-Data/next/engine-after-move.txt`, unless it is the engine this build was made for
(`engine_manager::note_engine_after_move`). The snapshot reports it as
`engines.offer_after_move`, and the window offers this version's engine of that kind with
the first start's card until the catalog's engine of that kind is installed: *Your NVIDIA
engine came with an earlier version of LocalSR. Download the one for this version.* An
install or import of that kind, or *Not now*, ends the offer. Meanwhile the old engine runs
where this version can (same worker protocol, files that match its signed list); one it
cannot run leaves the copy on its bundled engine, or without one in the CUDA zip.

The Windows CUDA zip carries no engine. Its first start shows *No engine yet* in the status
bar instead of the missing-engine error (`worker::start_failure`), and the engine card
offers the edition's own engine (*This copy has no engine yet. Download the NVIDIA engine,
or import its files under Settings › Performance › Engine.*).

The settings file keeps a model folder or Save to folder inside the portable folder
relative to `LocalSR-Data` (`models`, `../Results`; `portable_copy::stored_path`), so the
copy finds them on another drive letter or mount; other paths stay in full. A Save to folder
that is not on this computer (neither it nor its parent exists) gives way to the default
folder until LocalSR quits, with a message at start; the file keeps the chosen folder until
the user chooses another one (`portable_copy::OutputFallback`).

To update by hand, unpack the new zip, quit LocalSR, and move `LocalSR-Data` from the old
folder into the new one. Store editions and the .deb are never portable.

Where a portable copy differs from an installed one (moved here from
[Known limitations](../KNOWN_LIMITATIONS.md)):

- It does not start from a folder it cannot write to (a read-only stick or share, a CD, a zip
  opened in place): a message says so, and nothing is written. There is no "run without saving"
  mode: the engines live in the same `next` folder as the queue and the settings.
- Approvals of your own `.pth`, `.pt` and `.ckpt` files are asked again on another computer or
  account: their key stays with the account (the macOS Keychain, Windows DPAPI, the Linux keyring),
  never in the folder. On Linux without a keyring, approvals last until LocalSR quits. Approvals in
  the settings of a folder that someone hands you are always asked again.
- LocalSR's own files stay in the folder; the system and the graphics driver keep caches of their
  own. On macOS the window's web data stays in `~/Library/WebKit/com.localsr.desktop.next` (it
  holds only the welcome note's "seen" flag), macOS keeps its own preferences and window state for
  the app, and Core ML keeps compiled models in `~/Library/Caches/localsr-worker`. Windows' and the
  GPU drivers' shader caches stay where the system keeps them.
- macOS runs a downloaded app that was not moved in Finder from a random read-only place (App
  Translocation). LocalSR asks macOS where the original is and keeps its data beside that; if
  macOS cannot say, the copy runs as an ordinary one with its data in the account. The first start
  from Downloads can ask for access to the Downloads folder.
- Windows relies on the WebView2 runtime that Windows 10 and 11 include; a zip cannot install it
  as the installer does. Starting `LocalSR.exe` from inside the zip without unpacking it shows a
  message instead.
- One LocalSR runs at a time. A second start of another copy (a portable and an installed one, or
  two portable ones) brings the running one forward on Windows and macOS. On Linux, where an
  AppImage runs from a new place each time, a portable copy has its own single-instance name, so it
  and an installed copy can run side by side, each with its own data.
- A file over 4 GB cannot go on a FAT32 drive: such a model download is refused before it starts.
  Use exFAT or NTFS.

### Anonymous update-check count

After a successful check, direct builds send one request, at most once per UTC day, to
`https://macmini-ci.tail34a4e0.ts.net/ping/update-check?v=<version>&t=<platform key>&c=<channel>`,
for example `v=0.1.6-beta&t=darwin-aarch64-mps-native&c=beta` or
`t=windows-x86_64-cuda-native`. It carries no install or user ID and no cookies,
times out after five seconds and never affects the check. The app keeps only the date of the last count it sent, in
`update-count-day` beside the settings; a failed send is tried again at the next check. The usage counter counts active
installs per day without storing the IP address (see `packaging/hosting/stats/`).
Turn it off with **Send an anonymous daily count with update checks** in
**Settings → Privacy & updates** (setting `anonymous_update_count`). With the launch check off, the count is
sent only after a check you ask for. Store editions and loopback test feeds never
send it; `LOCALSR_USAGE_PING` points a build at another HTTPS endpoint.

## Build identity

Each build carries its update configuration at compile time; changing a value
means rebuilding the Rust host.

| Variable | Meaning |
| --- | --- |
| `LOCALSR_UPDATE_PUBLIC_KEY` | Updater public key in the format written by `tauri signer generate`; never the private key |
| `LOCALSR_UPDATE_FEED` | HTTPS directory containing `stable.json` and `beta.json` |
| `LOCALSR_UPDATE_BACKEND` | The package's engine: `cpu`, `cuda`, `cuda12`, `rocm`, `directml`, `xpu`, `mps` |
| `LOCALSR_ENGINE_ID` | Immutable identity of the bundled engine build |
| `LOCALSR_UPDATE_KIND` | `native` for Tauri updater artifacts, `portable` for the unpacked Linux host, `deb` for the Debian package (updated by apt). A portable copy (zip) keeps its edition's `native`. |

Each release target in `ci/tauri-targets.json` names its update `backend` and
`kind`. The Windows and Linux workflows set the variables with
`scripts/release_targets.py --update-env <target> --commit <sha>`, which takes the
key from `packaging/updates/production.pub`. The engine id is
`<target>-<SHA-256 of the engine recipe>`; `release_macos_beta.sh` uses the same
calculator for macOS. The commit argument is not part of that identity: the
smoke step stamps it into each build's `.smoke.json` (`commit`) and `platforms`
refuses a report stamped for another commit. The installed host's `--headless-smoke-test` report states
its compiled identity (`update`), and the workflows fail when it is not the
expected one (`smoke_tauri_installer.py --update-target`).

The platform key in a feed is `<os>-<architecture>-<backend>-<kind>`:

| Edition | Platform key |
| --- | --- |
| macOS, Apple Silicon | `darwin-aarch64-mps-native` |
| macOS, Intel (Labs) | `darwin-x86_64-cpu-native` |
| Windows CUDA, CPU, DirectML | `windows-x86_64-cuda-native`, `windows-x86_64-cpu-native`, `windows-x86_64-directml-native` |
| Windows AMD ROCm (Labs) | `windows-x86_64-rocm-native` |
| Windows Intel XPU installer (Labs) | `windows-x86_64-xpu-native` |
| Linux CPU, CUDA, ROCm AppImage | `linux-x86_64-cpu-native`, `linux-x86_64-cuda-native`, `linux-x86_64-rocm-native` |
| Linux Intel XPU AppImage (Labs) | `linux-x86_64-xpu-native` |
| Linux CUDA 12 (Legacy) AppImage for Pascal and Volta (Labs) | `linux-x86_64-cuda12-native` |
| Unpacked Linux host | `linux-x86_64-<backend>-portable` |
| Linux CPU .deb | `linux-x86_64-cpu-deb` (no feed entry; reads `linux-x86_64-cpu-native`) |

The Stable channel rejects prereleases, and both channels reject entries whose
backend, package kind or worker protocol do not match the installed build. The
public beta feed is `https://localsr.com/updates/beta.json`. When localsr.com cannot be
reached, the app reads the same file from the latest GitHub release
(`https://github.com/HerRei/local-upscale/releases/latest/download/beta.json`), so each
release carries `beta.json` and `stable.json` as assets
([Releasing](releasing.md), `scripts/attach_release_feeds.py`).

## Feed format

The feed is Tauri's manifest format with a `localsr` object inside each platform
entry:

```json
{
  "version": "0.1.6-beta",
  "notes": "What changed and what to watch out for.",
  "platforms": {
    "darwin-aarch64-mps-native": {
      "url": "https://downloads.example.org/LocalSR-v0.1.6-beta-macOS-arm64.app.tar.gz",
      "signature": "BASE64_TAURI_SIGNATURE",
      "localsr": {
        "channel": "beta",
        "backend": "mps",
        "kind": "native",
        "protocol": 1,
        "engine_id": "engine-build-id",
        "size": 123456,
        "unpacked_size": 456789,
        "sha256": "64_HEX_CHARACTERS"
      }
    }
  }
}
```

Each entry's `localsr.statement_v2` is a small JSON document, base64-encoded, signed
with the updater key (`statement_v2_signature`). It states the release version,
channel, platform key, backend, kind, worker protocol, engine id, package `size`,
required unpacked size and package SHA-256, and for every application part
(`parts`), the engine manifest (`engine_manifest`) and every engine part
(`engine_parts`) its `name`, `size` and `sha256`. The feed itself is not signed, so the
app trusts those fields only when they equal the verified statement, and refuses a
version that is not newer than the installed one. A feed that relabels an older or
another edition's signed package, inflates a size, or renames, adds or drops a part is
rejected when the app reads it, before anything is downloaded. Only the download URLs
stay outside the statement: each file's own signature and the signed digest still decide
whether its bytes are accepted.

Statement format. `schema_version` 2 is the format above; the app accepts exactly this
format and requires it: an entry with no `statement_v2`, or with one that is unsigned,
unknown or of another version, is refused. A future format gets a new field name
(`statement_v3`) so one feed can serve several app versions. Clients before 0.3.8 read
only `localsr.statement` (`schema_version` 1: the same fields without the sizes and part
lists, and only the engine manifest's digest), which accepts no other fields, so every
entry keeps it unchanged next to `statement_v2` and those clients work with a new feed.
The signer writes and the feed check verifies both. Drop format 1 once no supported
client older than 0.3.8 remains.

The updater file is the `.app.tar.gz` on macOS, the NSIS installer on Windows and
the AppImage on Linux. A package above GitHub's 2 GiB file limit (the Linux CUDA
and ROCm AppImages) is published as 1,900 MiB parts. Its entry's `url` names the
first part, `localsr.parts` lists every part as a file with its own `name`, `url`,
`size`, `sha256` and `signature`, and `size`, `sha256` and the entry's `signature`
describe the whole AppImage. The app downloads and verifies each part, joins them,
and verifies the joined file before it can be installed. The parts must add up to
the package and stay below 2 GiB.

Sign an archive with `python scripts/beta_update_signing.py sign <archive>`; it
obtains the private key through the Keychain helper and never writes it to disk.
The Windows and Linux updater files are signed on the Mac as well:
`python scripts/beta_update_signing.py platforms <downloads> --feed
build/release-<version>/beta.json --commit <sha>` reads the build artifacts as
`gh run download` leaves them (one folder per release target). It first checks every
edition: the package against its checksum file and its installed smoke report
(version, update identity and release commit), and the engine package as the app's installer would
(part names inside the folder, no links, sizes, digests, a gzip tar of exactly
`file_count` safe regular files with the worker); for Windows CUDA the engine
manifest must be the one the smoke test installed. If anything fails it signs nothing.
Then it copies each file into a private temporary folder, checks the copy against
what it checked before, and signs only the copy, so a file that changes meanwhile is
never signed; a split AppImage is joined there and its parts are cut from that copy.
It adds the entries, each with its two signed statements, next to the macOS entry;
`release_macos_beta.sh` signs the macOS statements with
`beta_update_signing.py statement`. `python scripts/verify_prepared_release.py --feed
build/release-<version>/beta.json --commit <sha> --files build/release-<version>
--files <downloads>` then checks that the feed has exactly one entry per release
target with the right backend, kind, protocol and engine id, an engine package and
files below the size limit, and verifies both statements of every entry (including that the sizes and part lists match the entry) and every signature against
the updater public key over the local copies of the files. The engine manifest must
list the engine parts the feed names, and `unpacked_size` must cover the engine. The engine
inside the Mac app archive must be exactly the signed file list, by the rules the app reads
it with ([The Mac engine from the app package](#the-mac-engine-from-the-app-package)), and
must be plain regular files with the same permission bits as the engine package's (the
list has none, and the engine installs with those of the archive it comes from), so no Mac
update downloads its engine twice. All
files must be at the release's own GitHub download URL, or at the prefix named with
`--host`. The channel of the Windows and Linux entries is `beta` for a version with
a prerelease suffix and `stable` otherwise. Serve immutable files over HTTPS
and publish an entry only after installing it from the feed on a test machine.

A portable Linux update is a signed `.tar.gz` containing only `localsr-next`,
built with the embedded frontend. It replaces that executable and nothing else;
native libraries and the worker come from the installation or an engine package.
No published edition uses it.

## Engine payloads

The inference engine is versioned separately from the app. An unchanged engine
keeps its id across app releases. If the installed id equals the signed new id,
the client skips the separate engine download, extraction, copying and activation;
it installs only the application package. It continues to use an existing versioned
engine or the bundled engine. A changed engine is installed into
`LocalSR/next/engines/<id>/engine`. Every entry carries an `engine` object for users
who do need that engine:

```json
{
  "id": "new-engine-id",
  "manifest": { "name": "worker.engine-update.json", "url": "…", "size": 1234, "sha256": "…", "signature": "…" },
  "parts": [
    { "name": "worker.engine.tar.gz.part-0001", "url": "…", "size": 123456, "sha256": "…", "signature": "…" }
  ],
  "files": { "name": "worker.engine-files.json", "url": "…", "size": 4567, "sha256": "…", "signature": "…" }
}
```

The feed names the update form of the engine manifest, `schema_version: 1`, because
every installed release since 0.4.0 reads that form and refuses any other field
([releasing](releasing.md#older-releases)). The full manifest beside it, used for
offline import and by the installers, uses `schema_version: 2` and `format: tar.gz.parts` with the backend
(`CUDA`, `ROCM`, `CPU`, `MPS` or `DIRECTML`), `version`, `os` (`windows`, `linux`
or `macos`), `arch` (`x86_64` or `aarch64`), `protocol_version`, `engine_id`,
file count, unpacked size and per-part checksums. Every part and the manifest are
downloaded and signature-checked individually; extraction verifies checksums,
paths, file counts and free disk space. Parts must stay below 2 GiB. `unpacked_size`
reserves room for the app and the engine together, and a protocol handshake must
pass before the new engine is activated. Downloads and app updates unpack into a
fresh staging folder and keep the previous engine until the handshake, metadata
write and activation all succeed. On Windows the NSIS hook accepts the updater's
managed-engine flag, so a CUDA update never asks the user to locate payload parts
by hand.

`release_targets.engine_id` hashes sorted relative paths and SHA-256 file digests
for the worker sources (`src/localsr`), the target's hashed dependency lock,
`requirements/build-tools.txt`, the PyInstaller spec, entrypoint and hooks, the
media/NVIDIA packaging recipes, macOS media helper and worker entitlements, and
worker build helpers. macOS uses `uv.lock`, with the local package version removed.
The informational `localsr.__version__` and its comments are excluded; other code
in that module is hashed. Text line endings are normalized. App versions, commit
IDs, Rust/frontend changes, release asset names and edits to the release tooling
(`release_targets.py`, signing and feed scripts) do not affect the result; a change
to the hashing recipe itself bumps `ENGINE_ID_SCHEME`.
The input list is deliberately conservative: a build-helper change can invalidate
an engine even if its final bytes happen to be identical. When adding an engine
input or changing a toolchain outside these files, update the recipe list/build
recipe so the id changes. Build with the reviewed dependency locks; a manually
changed environment is not evidence that the old engine id can be reused.

CI compiles this id into the host before building, and installed-package smoke
checks, signing and feed verification independently calculate the same id. The
feed's `engine_id`, `engine.id`, and signed statement carry it. Compatibility
continues to depend on worker protocol versions; different engine ids select
payloads and do not imply incompatible protocols.

Each engine package also has a file list, `<package>.engine-files.json`, signed with the
updater key like the other files and named by the feed's `engine.files`. It states
`schema_version` 1, the `engine_id`, `version`, `os`, `arch`, `backend` and
`protocol_version`, the package's `parts`, and for every file the archive unpacks its
`path`, `size` and `sha256`. `prepare_engine_payload.py` writes it from the files it
archives (or, with `--reuse`, reads it from the archive); the signer and
`verify_prepared_release.py` read the archive again and require exactly that list. The
release statement does not cover the list, because the clients that require the
statement's exact fields predate it; the list's own signature and the identity it
states bind it to one engine and host.

An installation (an app update, the engine manager or an offline import) refuses a
package without a list, a list that names another engine, host or package, and a package
whose unpacked files differ from the list in any path, size or digest. The engine's
folder keeps the list and its signature (`engine-files.signed.json`) beside
`meta.json`. Every later check of that engine (at worker start, **Verify**, recovery,
backups and the engine listing) checks the list's signature with the key compiled into
the host and compares the engine's files with the list; the file list in `meta.json` is
still written, for older versions after a downgrade, but no check reads it.

### The Mac engine from the app package

From 0.7.0 a Mac update whose engine changed takes that engine from the app package it
downloads anyway (`app_archive_engine.rs`; [design](design/delta-updates.md), step 0).
`release_macos_beta.sh` builds the engine package from the signed app's
`Contents/Resources/engine`, so both hold the same files (0.6.4: 4,308 of 4,308). The update
downloads the app package, the engine manifest and the signed file list, not the parts:
468 MB instead of 986 MB for 0.6.4, and Software Update shows that size.

- **Download.** After the app package, the manifest and the list have downloaded and verified,
  the app package is read once more as a stream; its size, SHA-256 and signature are checked
  over the bytes read, and nothing counts unless they pass. The files under
  `<bundle>/Contents/Resources/engine/` must be exactly the signed list: the same paths,
  sizes and SHA-256, none more or less. Only plain regular files and folders may be there: a
  link of either kind (wherever it points), a special file, a contiguous or sparse entry
  (including bsdtar's sparse form under a made-up name), a name that repeats in any case or
  an unsafe path is refused, and so are a second bundle and anything but a folder at the
  bundle, `Contents`, `Resources` or `engine`. The list must pass the checks it passes for
  the parts (signed with the update key, naming this engine, host and protocol, describing
  the manifest), and the manifest's parts must be the ones the signed release statement
  statement names. The size of the engine read and the number of its files are bounded by the
  list's, and `BoundedTarStream` caps GNU long-name/linkname and PAX extension headers at
  1 MiB before the tar reader buffers them, rejects sparse entries and PAX `GNU.sparse.*`
  records, and rejects case- or Unicode NFD-equivalent parent directories and filenames.
- **Fallback.** If anything differs, the update checks the room for the parts and downloads
  them as before (the size shown grows by them), and takes the parts for that engine id
  until LocalSR quits.
- **Install.** The app package is read and verified once (`read_verified`). The engine is
  unpacked from those bytes into the staging folder (`engines/.import-<uuid>/engine`) after
  a check for the room it needs, never beyond the manifest's file count and size; every file
  is synced, hashed where it lies and the files must be the signed list. Then
  `stage_engine_with` checks the code files again and runs the handshake, and
  `StagedEngine::publish` swaps the engine in, exactly as for the parts. The same verified
  bytes then go to the Tauri updater.
- **A failed copy.** The folders of the copy are made one at a time and never through a
  link, and the copy only creates new files (it never replaces one it wrote). If the copy
  fails before the handshake, nothing is published, the staging folder is removed and the
  installed engines and app stay as they were. If the app package does not hold the signed
  engine (a file differs, an unusable layout or archive), the download is dropped from the
  install, the engine id takes the parts until LocalSR quits, and Software Update offers the
  download again, which fetches the parts (the app package is kept). A failure of the disk (a
  full volume, a failed write or sync) only stops the update with its error: the package may
  be fine, and the next attempt starts from it again. A crash during the copy leaves only the
  staging folder, which the next start removes. A failed handshake stops the update as it
  does for the parts.

Windows and Linux (an installer and an AppImage, whose engine is not read), a Mac engine of
another backend, and every release in `OLDER_RELEASES` download the parts as before. The
release still publishes them, and the feed, the release statement, the update manifest and
the file list do not change.

### Engine chunk delta updates

From 0.7.0, release builds also publish a content-defined chunk store beside the full engine
parts (`engine_chunks.rs`, `src/bin/engine_chunks.rs`; [design](design/delta-updates.md), step 1):
one signed zstd-compressed chunk index (`<package>.engine-chunks.json.zst`, named by
`engine.chunks` in the feed) and one or more `<package>.engine-chunks.pack-NNNN` files (named
by `engine.packs`), each below GitHub's 2 GiB asset limit.

- **Local reuse and HTTP Range fetching.** When installing or updating an engine whose feed
  entry names `chunks` and `packs`, LocalSR verifies the minisign-signed chunk index against
  the signed `engine-files.json` list (matching `engine_id`, `os`, `arch`, `backend`,
  `protocol_version`, `file_list_sha256`, every file's path, size, and SHA-256, and strict
  case/Unicode-NFD alias checks). It scans any existing installed or bundled engines of the
  same platform read-only to index reusable FastCDC chunks (64 KiB–512 KiB, 256 KiB target),
  merges missing chunks into bounded HTTP `Range` requests against the pack URLs (checking
  exact `206 Partial Content` offsets and both stored zstd and decompressed SHA-256 digests),
  and writes fetched chunks into a private verified cache under `LocalSR/next/updates/chunk-cache`.
- **Reassembly, verification and fallback.** Every target file is rebuilt into a fresh staging
  directory using strict plain-file writes (or copy-on-write reflinks when an entire unchanged
  local file matches) and verified against the signed `engine-files.json` before running the
  worker protocol handshake and atomic engine activation. If the server does not serve valid
  byte ranges, a pack is unreachable, or the chunk store fails validation, the update falls back
  to the full signed engine `parts` for that session; older updaters ignore `chunks` and `packs`
  and continue using `parts`.

### macOS app bundle delta updates

From 0.7.0, macOS releases also publish a content-defined bundle chunk store beside the signed
`.app.tar.gz` (`macos_bundle_installer.rs`, `src/bin/engine_chunks.rs`; [design](design/delta-updates.md),
step 2): one signed zstd-compressed bundle index (`<package>.app-chunks.json.zst`, named by
`app_chunks` in the feed) and one or more `<package>.app-chunks.pack-NNNN` files (`app_packs`).

- **Cryptographic binding and local reuse.** `app_chunks` is minisign-signed and bound by
  `archive_sha256` to the signed `ReleaseStatement` (and by `engine_files_sha256` to the signed
  `engine-files.json`). LocalSR scans the running `.app` bundle and any installed engines
  read-only, fetches only missing FastCDC chunks over HTTPS `Range` requests, clones unchanged
  files via APFS reflinks, and re-verifies every file, permission bit, and internal relative
  symlink (refusing any escaping symlink or any link inside `Contents/Resources/engine/`).
- **Atomic swap, signature checks and rollback.** Before swapping, LocalSR stages the verified
  candidate `.app` beside the running bundle, checks `codesign --verify --deep --strict`,
  matching `TeamIdentifier` and Gatekeeper (`spctl --assess --type execute`) for Developer ID
  builds, verifies `--headless-update-version`, writes a durable swap journal
  (`macos-bundle-swap-journal.json`), exchanges the bundles atomically via
  `renamex_np(..., RENAME_SWAP)`, re-checks the swapped bundle, and rolls back automatically on
  failure or on next launch after a crash. When the bundle parent folder is not writable without
  administrator rights or the app runs under App Translocation, LocalSR falls back cleanly to
  the full `.app.tar.gz` (step 0) with no privilege escalation.

An engine installed by an earlier version has no list. It stays installed and selected
but is not started until it has one; until then the bundled engine runs. On Windows CUDA
the engine beside the app is not part of the package (`external_engine` in
`ci/tauri-targets.json`): the installer unpacks it from separate parts, and an update the
updater manages keeps `$INSTDIR\engine` as an earlier version left it, so after an update
from 0.6 it is 0.6's engine, which would drop the job fields it does not know. From 0.7.0
the installer's `--install-engine` writes the manifest's engine id into the engine folder
(`localsr-engine-id.txt`, `engine_payload::BUNDLED_ENGINE_ID_FILE`) before it renames the
folder into place, and a Windows CUDA host runs that engine only when the id is the one it
was built for (`updates::bundled_engine_is_hosts`); a Microsoft Store package, which the
Store replaces whole, is exempt. This one rule covers every start, the
fallback after an installed engine failed and the fallback from an engine marked **Needs
reinstall**. A fresh install or a manual reinstall is trusted; an unnamed folder (left by
any earlier installer) is never run; an engine kept through a 0.7.x update the updater
manages is trusted while the engine id is unchanged; a 0.6 installer swaps the whole
folder and so drops the name. While the active engine or the one the host was built for
waits for its list and nothing else may run, the status bar shows *Waiting for the engine's
file list*; with no engine at all an installed Windows CUDA build shows *No engine for this
version* with Download, import, or running this version's installer again with its parts.
Every read of the feed that settles a waiting engine (its list kept, or the engine marked
for reinstallation) starts the engine again. The Engine dialog lists such an engine as
*Waiting for its file list*, not **Needs reinstall**, with *Check again* (a read of the
feed), *Download*, why the last read did not bring the list, and, offline, the import of
this version's engine package with its `.engine-files.json`; where the engine that came
with the app runs meanwhile, it says so. LocalSR fetches
the list that the feed names for that engine id and keeps it once the engine's files
match it: at start, before an engine is chosen, when the launch check is allowed or the
engine was installed by the update that just ran, and whenever the feed is read (update
checks and the engine catalog). While the launch check is off, a notice at start asks
for one **Check for Updates…** and a restart, or offline for that import. An engine whose files do not match its
release's list, or whose id the feed that was read does not name, is marked **Needs
reinstall**: LocalSR no longer checks it against the feed or names it in that notice. A
list that cannot be downloaded leaves the engine waiting for the next read. An engine an
updater of 0.4.0 to 0.5.0 left without metadata is recorded the same way, for the id the
host was built for, after a handshake.

The Windows and Linux workflows write the separate payload next to the app with
`scripts/prepare_engine_payload.py --target <target>`, using the bundled engine
or adopting Windows CUDA's adjacent parts. The application package still contains
its bundled engine (including the large Linux AppImage). Reusing the id avoids the
additional 16–19 GB engine payload and its installation; it does not turn that
AppImage into a small host-only download.

## Moving from Windows/Linux 0.3.3–0.3.6 to 0.3.7

Inspection of `release/v0.3.3-beta` through `release/v0.3.6-beta` shows the same
behavior: `UpdateConfig::enabled()` requires a nonempty updater public key,
backend and engine id. The Windows/Linux build workflows and build helper do not
set them (only the macOS release script does). These builds do not fetch the feed,
show an update-at-launch notice, or provide a feed-driven download-page link.
An explicit check returns “Signed updates have not been configured for this build”.
Changing `notes`, `url`, or any other feed field cannot reach those binaries.
Do not point an updater package URL at an HTML download page.

Put this notice on the download page and in the 0.3.7 release body:

> Windows/Linux users of 0.3.3–0.3.6: install 0.3.7 once from
> https://localsr.com/download/ to enable future in-app updates.
> Your settings, queue and downloaded models stay in your existing profile.

Finish or cancel jobs and quit every LocalSR process first. On Windows, download
the **same backend and architecture**, run the full 0.3.7 installer, and select the
existing installation folder (particularly if the old installation was moved).
For CUDA, keep every matching `.engine.tar.gz.part-*` file beside the installer.
On Linux, download the same backend's complete 0.3.7 AppImage (join all numbered
parts in order if provided), replace the old file while it is closed, and run
`chmod +x` on the new file. Keep its old name/path if launchers or a user service
refer to it. Restart the app/service and verify 0.3.7 before discarding the old copy.
Do not delete the LocalSR profile or model cache. Microsoft Store users update
through the Store. Subsequent direct Windows/Linux builds carry the updater
identity and can consume the signed feed.

## Verification and recovery

What the updater guards against is installing bytes it has not verified: a feed it
cannot trust, a download changed in transit, or a file swapped in its own folders
after the check. It installs and runs only bytes it verified where they are installed
from: Windows and macOS verify the package in memory and hand over those bytes, an
AppImage or portable update verifies the copy it then renames into place, an
engine package is installed from the manifest bytes that were verified, and a Mac engine
taken from the app package is unpacked from the app package bytes that were verified and
then go to the updater. Temporary
files are created exclusively, never through an existing file or link. A process
running as the same user can still replace the installed app directly; the updater
does not defend against that.

Downloads stream to partial files and must pass size, SHA-256 and minisign
checks. An interrupted or cancelled transfer can never be installed; complete
verified files are reused after another check. Installation verifies the files
again and checks free space.

Before installing, LocalSR saves settings and recipes, backs up the queue
database including its WAL, and copies the profile to `LocalSR/next/backups`. A
version marker makes the next app version back up existing data before it opens
or migrates the database. Downloaded models are never moved or removed.

Settings that cannot be read are never overwritten by a routine save. The app offers to keep the original as a recovery copy and start with defaults; recipes in that file can be recovered by hand. Settings from a newer version are left untouched, and this version uses defaults without saving changes. They do not block an update.

An AppImage or portable Linux update runs a startup smoke check of the new host
before removing the previous one, restores it if the check fails, and rolls back at
the next start when a crash interrupted it. On macOS and Windows the platform
installers handle replacement; their failure paths are covered by the
installed-package checks in [Testing](testing.md), and a Windows installer that fails
halfway is repaired by running the full installer.

## Testing the updater locally

Debug builds accept `LOCALSR_TEST_UPDATE_CONFIG`, the path of a JSON file with
`public_key`, `feed`, `backend`, `engine_id` and `kind` (the fields of the build
identity). The feed must start with `http://127.0.0.1:`; downloads from that host
may then use plain HTTP. Two local builds, a disposable key from `tauri signer
generate` and a feed served from the loopback interface exercise the whole flow
without touching the public feed:

1. Build an older and a newer debug package with
   `scripts/build_tauri_preview.py --debug --bundles appimage` (or `nsis`); for the
   second build raise `version` in `desktop/src-tauri/tauri.conf.json` locally and
   pass `--skip-worker`.
2. Write the newer package's engine package with
   `scripts/prepare_engine_payload.py --target <target> --output <feed folder>
   --engine build/tauri-preview/worker-dist/engine`, copy the package there and
   sign every file with `tauri signer sign`.
3. Write `beta.json` with the newer version and an entry for the edition's
   platform key whose `engine_id` differs from the config's, with a format 2 release
   statement (`statement_v2`) signed by the test key (see [Feed format](#feed-format)), serve the folder with
   `python3 -m http.server --bind 127.0.0.1`, and start the older build with
   `LOCALSR_TEST_UPDATE_CONFIG` pointing at a config with the test public key.

Release builds ignore the override and require HTTPS. The regression suite covers
channel, backend and protocol matching, missing engine payloads, invalid
signatures with a recomputed checksum, interrupted transfers, split packages,
release statements, files swapped after their check, planted links at temporary
names, insufficient disk space, settings preservation, the AppImage swap with its
lock, startup rollback after a crash, the Windows confirmation at the next start, and the
Mac engine from the app package (`app_archive_engine/tests.rs` and
`updates/tests.rs`, `engine_from_app_archive`: taken when it is the listed engine; the parts
for a changed, missing or extra file, a link, a strange layout, an app package that is not the
signed one, a list that is not this release's, long (GNU and PAX) names, sparse and
contiguous entries; no refusal for a full disk or a failed write, which stop the update, and
a crash at every file; the parts as before on every other edition). With
`LOCALSR_REAL_MAC_RELEASE` naming a folder with a published Mac app package, engine
manifest and part, the ignored test `a_published_mac_app_archive_holds_its_engine_package`
checks a real release (a release checklist step, run on the built folder before publishing:
[Releasing](releasing.md)). The production candidate test downloads a real signed archive through
the app's own downloader and checks that truncation and substituted content are
rejected.

## Crash safety tests

Test-only fault points (`update_storage::fault`, compiled under `cfg(test)`) let the
tests fail, or "crash" without any cleanup, at every step of the AppImage swap and its
recovery, of the engine package install (`engine_payload::recover_install` finishes or
undoes a killed install at the next one) and of the Windows pending-install marker.
Each run asserts one working executable or engine, no journal and no stray files.
A stop is named by its position in the run, not by its name, so a step that runs more
than once (the journal is written twice, the engine archive has one extraction per
entry) is stopped at each occurrence. The swap runs with the journal beside the
application and in another folder, with a hard-linked and a copied backup, and
recovery is itself killed at every step after a crash at every step of the swap. The
tests also record which files and folders were synced, to pin the order "durable, then
renamed, then the old one deleted".

On the engine side, the old engine is deleted under the name `engine.deleting-<pid>`,
so an `engine.previous-<pid>` is always a whole engine and recovery restores only one
that holds the worker. Recovery touches only folders named
`engine.installing-|previous-|deleting-<pid>`. At every start the application also
runs it for the `engine` folder beside the executable (the Windows installer's
layout), so a crash between the two renames of an installation does not leave the
application without an engine until the next installation. Two installations of the
same engine folder at once are not supported (the application runs once, and the
Windows installer is one wizard); recovery assumes none runs.

## In-app engine manager

Direct Windows and Linux builds can install, switch, import and remove inference
engines of their own OS and architecture without downloading a separate installer
or AppImage:

- **Catalog and GPU recommendation.** The host reads all signed engine entries for
  its OS, architecture and package kind from the verified update feed (including
  entries for backends other than the compiled one, and for the current release
  version). Windows detects DXGI adapters (`NVIDIA` maps to `cuda`, `AMD` or
  `Intel` to `directml`, otherwise `cpu`); Linux parses `lspci -nn` vendor IDs
  (`10de` for `cuda`, `1002` for `rocm`) and `nvidia-smi` when available.
- **On-demand install and offline import.** `install_engine` downloads the signed
  engine manifest and parts into `LocalSR/next/updates/engine-cache/<id>` using
  HTTP Range `.part` files so interrupted or cancelled downloads resume across
  restarts. `import_engine` installs a downloaded `*.engine-payload.json`, its
  `*.engine-files.json` list and its parts from disk using companion `.sig` files
  (or matching verified catalog signatures). Both verify minisign signatures and
  SHA-256 digests, unpack the engine, compare it with its signed file list and run
  its protocol handshake in a staging folder. Under the job lock, LocalSR renames
  the payload, its signed file list and its `meta.json` together and activates the
  engine through `active-engine.txt`. For a same-ID replacement, LocalSR keeps
  the previous payload and metadata until the replacement completes its first
  normal worker handshake. A start that finds an incomplete or invalid replacement
  can restore the previous copy after verifying it. An app-update rollback also
  restores the previous engine when the update replaced it. For schema 2 manifests,
  `import_engine` also refuses packages for another OS, architecture or protocol
  version, or a version older than the installed version of that backend. Both
  test a staged engine before replacing an existing one. Installed engine folders
  need metadata from a verified install before they can be selected. Older
  metadata from a handshake alone is insufficient. These engines show **Needs
  reinstall**. Choose **Use** to download and install the signed engine again.
  Recovery also handles older backups that contain only a payload. LocalSR can
  start a recovered payload when the remaining metadata verifies it. If a job
  starts during a download or handshake, the swap is refused before replacing the
  active engine and can be retried once the job ends. Network fetches are refused
  before `privacy_choice_made`, in Store editions, while jobs run, or when free
  disk space is insufficient.
- **Switching, verification, fallback and app updates.** `use_engine` switches
  between installed engines and the bundled CPU fallback; `remove_engine`
  deletes an inactive engine folder. Listing, starting, verifying, staging and
  removing engines require real directories under `engines/`. LocalSR refuses
  symbolic links and Windows reparse points, including junctions. At every worker
  start, LocalSR checks file sizes and hashes the worker executable, native
  libraries, Python code and archives such as `base_library.zip`, the packages'
  `entry_points.txt` and the native editing helper. It rejects every file the signed
  file list does not name, except the `.DS_Store` and `._` files Finder leaves in
  folders, Explorer's `Thumbs.db` and `desktop.ini` and Dolphin's `.directory`, unless
  such a file is code by its name, permissions or contents; empty folders do not count.
  Nothing the engine runs writes into its folder (caches go to the user's cache folders,
  and the frozen worker writes no bytecode). After an engine stopped in a way LocalSR did
  not ask for (anything but Stop, quitting, an engine switch, a new model folder or a
  restart LocalSR forced), whatever its exit code, its next start hashes every code file
  again.
  Startup verification runs in the background with the bundled engine available
  as fallback. The **Verify** button runs a full SHA-256 check of every recorded
  listed file. If verification fails and no previous copy can be recovered at startup,
  LocalSR marks the engine **Needs reinstall**, clears its active selection and
  falls back to the bundled engine. Failed installed engines are excluded until
  the user selects Use or reimports them. App updates keep the user's chosen backend
  and update that backend's engine alongside the host.

  The publisher signs the payload manifest, the archive parts and the engine's file
  list. Later checks compare the engine files with that signed list, whose signature
  they check each time ([Engine payloads](#engine-payloads)).
- **Interface.** After the first-launch setup screen's Continue, if the recommended
  GPU engine is not installed, LocalSR offers one dismissable card to download it
  (remembered via `gpu_download_notice_dismissed`). The same engines, progress,
  removal and offline `.engine-payload.json` import remain reachable under
  **Settings › Performance › Engine › Change…** on direct Windows and Linux builds.
