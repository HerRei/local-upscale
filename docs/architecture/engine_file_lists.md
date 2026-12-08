# Signed engine file lists

Every engine package has a file list that the release signs: the path, size and SHA-256 of each file the package unpacks. The app installs an engine only when its unpacked files are exactly that list, and checks an installed engine against the list every time it starts it. This page describes the list, who reads it, what happens to an engine that has none, and the rule that keeps the engine beside a Windows CUDA app from running when it is not the host's. The update flow, the feed and the engine manager are in `docs/updates.md` ("Engine payloads", "Verification and recovery", "In-app engine manager"); they are not repeated here.

## Who owns what

- The release scripts write and check the list. `engine_files_document` in `scripts/prepare_engine_payload.py` writes `<package>.engine-files.json` from the files it archives (or reads it from the archive with `--reuse`). `scripts/verify_prepared_release.py` and `scripts/beta_update_signing.py` read the archive again and require the same bytes. The workflows attach `*.engine-files.json` to the release (`.github/workflows/`).
- The host (Rust) is the only reader on a user's machine: `desktop/src-tauri/src/engine_files.rs` parses and verifies a list, `updates.rs` compares engine folders with it and chooses the engine to start, `engine_manager.rs` installs, imports, verifies and fetches lists, `engine_payload.rs` unpacks the package and writes the installer's marker, and `worker.rs` starts the engine and words the waiting state.
- The window (`desktop/src/EngineManagerDialog.svelte`, `desktop/src/lib/engines.ts`) shows the state through `InstalledEngine.awaiting_file_list`, `needs_reinstall` and `file_list_error` (`desktop/src-tauri/src/types.rs`). The engine itself (the Python worker) knows nothing of the list.

## The file

- The feed names the list in `engine.files` (a `DownloadFile` with name, url, size, sha256 and signature; `EngineUpdate::file_list` in `updates.rs`). It is signed with the update key like the other files.
- `engine_files.rs` accepts it only when the minisign signature verifies with the key compiled into the host, it is at most 32 MiB, and its fields read as a `Document`: `schema_version` 1, `engine_id`, `version` (semver), `os` (`windows`, `linux`, `macos`), `arch`, `backend`, `protocol_version`, `parts` and `files`. Unknown fields are refused. The file list must pass `valid_engine_file_list` in `updates.rs`: canonical relative paths, lower-case 64-digit digests, no two paths that differ only in case, and the worker executable among them. Files are kept sorted by path.
- `EngineFileList::names` says whether a list belongs to engine `id` on this host: the same id, OS and architecture and this host's `PROTOCOL_VERSION`. `EngineFileList::describes` says whether it belongs to a given manifest: the same parts, file count, unpacked size and backend.
- The release statement does not cover the list, because older clients require the statement's exact fields. The list's own signature and the identity it states bind it to one engine and host.

## Where state lives

- `<next_root>/engines/<id>/engine-files.signed.json` (`SIGNED_LIST_FILE`): the signed text exactly as published and its signature, written atomically beside `meta.json` (`EngineFileList::write_into`). `engine_files::installed` reads it back and verifies it each time. It returns `Signed`, `Missing` (no file), or `Invalid` (unreadable, a link or special file, not signed with the key, or for another engine).
- `<next_root>/engines/<id>/meta.json` (`EngineMeta`): still written with the file list for older versions after a downgrade; `signed_engine_files` does not read it. Its `verified_install` flag is what **Needs reinstall** means: `mark_engine_needs_reinstall` clears it.
- `<next_root>/updates/engine-cache/<id>`: where a list fetched for an installed engine is downloaded and then removed.
- `file_list_errors` in the engine manager's state (`state.engines`): in memory, the reason the last feed read did not give an engine its list.

## Install and import

- An installation (the update, `install_engine`, `import_engine`) downloads or reads the list, verifies it, and requires `names` and `describes` before it unpacks anything (`install_engine_package_for` in `updates.rs` for the update; the same checks in `install_engine` in `engine_manager.rs`). After unpacking, `require_listed_files` requires the unpacked files to equal the list in every path, size and digest. A package without a list is refused.
- An offline import reads `<package>.engine-files.json` and its `.sig` beside the `.engine-payload.json`, or the catalog entry's list when the `.sig` files are missing (`verify_imported_files`, `imported_list_path`).
- The list is written into the staging folder with `meta.json` and moves into place with the engine (`StagedEngine::publish` in `updates.rs`).

## Checks of an installed engine

`verify_engine_directory` compares the engine folder with the signed list in three strengths (`EngineCheck`): sizes only, sizes plus a hash of every code file, and a hash of every file. It refuses a file the list does not name, except the folder-view files Finder, Explorer and Dolphin leave (`.DS_Store`, `._*`, `Thumbs.db`, `desktop.ini`, `.directory`) when they are not code by name, permissions or content, a file with another size, a missing file, and links.

- The engine listing and the engine dialog use sizes only (`quick_verify_engine_files`).
- Every worker start uses sizes and code hashes (`start_engine_candidates`, `check_engine_files` with `hash_code`). A failed start check marks the engine **Needs reinstall**, clears the active selection and falls back to the bundled engine.
- **Verify** and the check of a backup use the full hash (`full_verify_engine_files`, `engine_backup_verifies`).

## An engine without a list

An engine installed by a version before signed lists has no `engine-files.signed.json`. `engine_lacks_file_list` finds it. It stays installed and selected but is not started until it has a list.

- `engine_awaits_file_list` says which engines can take one: the folder has a worker and either host metadata that is valid (`engine_meta_valid_for_host`), or, for the id this host was built for only, no `meta.json` at all (what the updaters of 0.4.0 to 0.5.0 left).
- Anchoring is fetching and keeping the list. `anchor_installed_engines` takes the catalog entries read from the feed and, for each such engine, downloads the list the entry names, verifies it, and calls `updates::anchor_installed_engine`. That function requires that the list names the engine, that the engine still has none, and that its files match the list (code-hash check). With valid metadata it then writes the list and metadata naming the listed files. An engine without metadata is recorded only for the compiled id, only with no pending start, and only after a protocol handshake. The list is written before `meta.json`.
- When it runs: after every read of the feed (`anchor_from_catalog`, called from the update check and the engine catalog); and once at start, before an engine is chosen (`anchor_installed_engines_at_start`), for the active engine and the compiled id, when the privacy choice has been made and either the launch check is on or that engine was installed by the update that just ran (`pending_engine_token`). It waits for the feed at most 60 seconds. Store editions and a disabled updater never anchor.
- If the launch check is off, `engine_waiting_notice` shows a notice at start asking for one **Check for Updates…** and a restart, or an offline import.
- Outcomes: the list is kept and the engine runs; the files differ from the list, or the feed's entries do not name the engine, and the engine is marked **Needs reinstall** (`mark_engine_without_list_for_reinstall`), so it is not checked against the feed again; the list cannot be downloaded or checked, and the engine keeps waiting for the next read, with the reason in `file_list_error`. Any outcome that settles an engine restarts a start that waited (`worker::start_after_file_list`).

## The waiting state

- A start with no engine it may run, while the active engine or the compiled one waits for its list, ends with `ENGINE_AWAITS_FILE_LIST` (or `ENGINE_FAILED_AND_AWAITS_FILE_LIST` when another installed engine failed its check at the same start). `start_failure` in `worker.rs` turns it into the status *Waiting for the engine's file list* with the way out: **Check for Updates…**, or offline the import of this version's engine package with its `.engine-files.json`. On an installed Windows CUDA build it adds that running the installer again with its parts installs the engine.
- The engine dialog lists such an engine as *Waiting for its file list*, with **Check again**, **Download**, the last error, and a note that the bundled engine runs meanwhile where it does (`EngineManagerDialog.svelte`). It is not **Needs reinstall** (`needs_reinstall: !verified && !awaiting`).
- **Verify** on an engine without a list returns an error that asks for a feed check or a reinstall.

## The Windows CUDA installer marker

On Windows CUDA the engine beside the app is not in the application package (`external_engine` in `ci/tauri-targets.json`); the installer unpacks it from separate parts (`packaging/windows/engine-payload.nsh`, `--install-engine`). An update the updater manages keeps `$INSTDIR\engine` as an earlier version left it, so it could be the previous version's engine, which would drop job fields it does not know.

- `engine_payload::install` (the installer's path) writes the manifest's engine id into `<engine folder>/localsr-engine-id.txt` (`BUNDLED_ENGINE_ID_FILE`) in the staging folder, before the folder is renamed into place. A manifest that already contains a file of that name is refused. A manifest without an engine id (schema 1) writes none, so a later install drops the name. The versioned installs of the engine manager and the updater never write it (`install_manifest_with_files`).
- `bundled_engine_id` reads it: a regular file of at most 512 bytes holding a safe id.
- `bundled_engine_needs_name(compiled_id, backend, os, store)` is true only for a host with a compiled engine id, on Windows, with the `cuda` backend, outside the Microsoft Store. `bundled_engine_is_hosts` then requires the marker to equal the compiled id; for every other host it is true without looking.
- `trusted_bundled_engine` applies this to the engine beside the app in `bundled_engine_executable` (`worker.rs`) and in `worker_engine_choice_for` and `verified_worker_engine_start_for`. So the rule holds for every start, for the fallback after an installed engine failed, and for the fallback from an engine marked **Needs reinstall**.
- Consequences: a fresh install or a manual reinstall of this version is trusted; an unnamed folder, left by any earlier installer, never runs; a folder named with another id never runs; an engine kept through an update that the updater manages runs while the engine id is unchanged; a 0.6 installer swaps the whole folder and so drops the name. A Microsoft Store package carries its engine and the Store replaces it whole, so it is exempt. A development build without a compiled id runs what it ships.
- With no engine that may run, an installed Windows CUDA build shows *No engine for this version* with Download, import, or the installer run again with its parts (`start_failure`, `engine_outside_package`).

## Needs reinstall

An installed engine is **Needs reinstall** when its metadata has `verified_install` false or its signed list and files do not agree, and it is not waiting for a list. It is neither started nor selectable; **Use** downloads and installs the signed engine again. Writers of the mark: the start check, **Verify**, anchoring of a list-less engine whose files differ or which the feed does not name, and the check at an app update.

## Tests

- `desktop/src-tauri/src/engine_files/tests.rs`: a list signed with the release key is read and names its engine; another signature or changed bytes are refused; a list of another shape is refused; an installed list is missing, signed or invalid. `desktop/src-tauri/src/engine_files/test_signing.rs` holds the disposable test key.
- `desktop/src-tauri/src/updates/tests.rs`: `an_engine_package_installs_only_with_its_signed_file_list_and_keeps_it`, `a_changed_signed_size_or_part_list_is_refused_before_any_download`, `engine_start_refuses_every_file_its_list_does_not_name`, `an_engine_whose_files_and_recorded_list_were_both_changed_is_not_started`, `a_removed_or_replaced_list_does_not_make_a_changed_engine_start`, the anchoring tests (`an_engine_recorded_by_an_earlier_version_waits_for_its_signed_list_and_is_then_started`, `an_engine_whose_files_differ_from_its_signed_list_is_marked_for_reinstallation`), and the marker tests (`only_the_editions_marked_external_engine_need_their_engine_named` reads `ci/tauri-targets.json`, `a_windows_cuda_host_never_runs_an_engine_beside_it_that_its_installer_did_not_name`, `a_store_package_runs_its_own_unnamed_engine`, and the neighbours).
- `desktop/src-tauri/src/engine_manager/tests.rs`: `recorded_file_list_catches_size_change_at_start_and_hash_change_on_verify`, `an_engine_the_feed_cannot_vouch_for_is_marked_for_reinstallation_and_no_longer_named`, the waiting tests (`an_engine_waiting_for_its_list_is_listed_as_waiting_not_as_needing_a_reinstall`, `an_engine_waiting_for_its_list_is_named_at_start_while_launch_checks_are_off`, `the_waiting_notice_names_the_offline_import`).
- `desktop/src-tauri/src/engine_payload/tests.rs` `the_installer_names_the_engine_it_installs_and_a_later_install_drops_the_name`; `desktop/src-tauri/src/worker/tests.rs` for the status wording of the waiting and no-engine states.
- `tests/test_tauri_release_tools.py` and `tests/test_tauri_build_script.py` cover the release scripts that write and verify the list and the installer's use of `--install-engine`.
