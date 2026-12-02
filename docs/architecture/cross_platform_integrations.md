# Desktop integrations

The Tauri host owns file pickers, native menus, notifications, file associations
and opening completed results. Its commands validate paths and call the native
operating-system services; the Svelte webview has no general shell or filesystem
access. The inference worker remains a separate Python process.

## Entry points

`desktop/src-tauri/src/launch.rs` parses files, folders, `--preset`, `--recipe`,
`--auto-start`, `--output-dir` and `--result-file`, and reads a `*.localsr-run` file (the same
request as JSON, for callers that cannot pass arguments; macOS delivers opened files as events
and `RunEvent::Opened` does the same). A run file without the plugin token (`plugin_token.rs`)
only adds its files. `run_report.rs` keeps the result file up to date and remembers per-file
output folders for the launch's own automatic start. The Lightroom Classic and Photoshop plugins use these:
[design](../design/adobe-plugins.md). The single-instance plugin forwards later launches to the
existing window. When that fails on Linux because the instance holding the D-Bus
name does not take the call (it died during it, #203), `hand_off.rs` starts the
executable again in place once instead of building the app a second time in the
same process; a second failure stops without opening the profile.
Directory expansion and duplicate handling live in `commands.rs`.
The frontend reconciles launch requests with the selected media type and cancels
automatic processing when a mixed selection needs a user choice. If models are
moving, automatic processing waits until the move finishes.

The Python `localsr` command forwards desktop launches to this host. Its
`process`, `watch` and `benchmark` subcommands run directly through the Python
engine.
[Launcher configuration](../../desktop/README.md#application-data).

## Platform actions

`desktop/src-tauri/src/integrations.rs` provides the optional integrations:

- macOS: Finder Quick Actions and a command-line launcher.
- Windows: per-user Explorer context-menu entries and a recipe picker.
- Linux: desktop entries, Dolphin service-menu actions and Nautilus scripts.

Installation and removal are explicit commands in the app's System integrations
panel. On Linux, register an AppImage only after moving it to its permanent
location. The installer and manifest declare supported image/video associations;
registration does not imply that every input codec or model works on every GPU.
Store-specific delivery and update behavior are described in the
[MSIX guide](../microsoft-store.md).

## Media and state

The Rust host authorizes individual source/result paths. It owns the queue
database, settings, recipes and verified model downloads. Completed comparisons
stay associated with their media and output paths while another job runs.
Linux video playback uses a loopback media server with bounded file authorization;
this does not upload video to a remote service.

The application identifier is `com.localsr.desktop.next` and its state lives under
`LocalSR/next`. Models stay in the shared `LocalSR/models` cache. A portable copy keeps its
models elsewhere (see below).

## Portable copies

A copy with the file `LocalSR-portable.txt` beside the app is portable
(`desktop/src-tauri/src/portable_copy.rs`). The marker is in the `-portable.zip` downloads
(`scripts/make_portable_zip.py`); `LocalSR.exe` sits beside it on Windows, the AppImage on Linux
and `LocalSR.app` on macOS. Store and .deb installs are never portable.

An installed copy keeps its models in `LocalSR/models`, under the account's local data folder.
A portable copy keeps them in `models` inside the `LocalSR-Data` folder beside the app, with its
settings, recipes, queue, engines, logs and caches (`AppPaths::laid_out`, `paths.rs`). It does
not read the account's `LocalSR/models`, and the zip carries no model files: its models
download into `LocalSR-Data/models`. Moving `LocalSR-Data` moves the models with it.

The model folder can still be changed under Settings > Storage. A folder inside the portable
folder is stored relative to `LocalSR-Data` and moves with the copy; a folder outside it is
stored in full and does not travel (`portable_copy::stored_path`; the Settings text says so).
The worker gets whichever folder is in use as `LOCALSR_MODEL_DIR` (`worker.rs`).

A copy that cannot write to `LocalSR-Data` does not start, and never falls back to the
account's folders. A model download over 4 GB is refused before it starts on a FAT32 drive
(`disk_room.rs`); use exFAT or NTFS. Updates, engines and the Windows CUDA zip are covered in
[Updates](../updates.md#portable-copies).

## Verification and limits

Rust tests cover argument parsing, directory expansion, integration scripts,
path authorization, settings and queue behavior. Svelte tests cover forwarded
launches, mixed media, batching, comparison ownership and cancellation. Python
launcher tests verify literal arguments, error handling and GUI-free CLI use.

Native file-manager behaviour and installed packages need checks on the real desktop; see
[Testing](../testing.md) and [Platforms](../platforms.md). A generated script is not evidence
for every desktop environment or graphics driver.
