# Smaller updates

Design for [#182](https://github.com/HerRei/local-upscale/issues/182), planned for 0.7.0.
Step 0 is built (`desktop/src-tauri/src/app_archive_engine.rs`, see
[Step 0](#step-0-070-the-mac-engine-from-the-app-archive-about-2-days)); nothing else here is
built yet. Line numbers refer to `e0cec23c` on `rc/0.7.0`; paths are relative to the
repository. MB means 1,000,000 bytes.

The update path decides what code runs on every installed copy. A mistake here can install
code nobody signed, or leave installs that no longer start. So the design keeps the one proof
the updater already relies on, the engine's release-signed file list, and adds nothing that
is trusted without it.

## Decisions

1. **0.7.0, step 0: a Mac update stops downloading the engine twice.** The engine inside the
   Mac app archive is the engine package, byte for byte (0.6.4: 4,308 of 4,308 files). The
   updater takes the engine from the app archive it downloads anyway and checks it against
   the signed file list. A Mac update with a changed engine goes from 986 MB to 468 MB.
   No release file changes.
2. **0.7.0, step 1: engine packages get a chunk store.** Next to the full parts, each
   release publishes a signed chunk index and pack files of compressed chunks (FastCDC,
   64 KiB average, zstd). An updater from 0.7.0 on downloads only the chunks that no
   installed engine on the computer has, with HTTP range requests. Measured on the published
   engines 0.6.3 → 0.6.4: Linux CPU 2.0 MB instead of 494 MB, Mac 6.3 MB instead of 518 MB.
   Every rebuilt file must match the signed file list before the engine is started, as today.
3. **The full packages stay** and stay what the signed release statement names. Updaters of
   the releases in `OLDER_RELEASES` never see the new fields and update as before.
4. **The app packages stay whole in 0.7.x.** The Mac app could shrink from 468 MB to about
   14 MB with the same chunk store, but only with an installer of our own for the app
   bundle. That is a later step with its own review.
5. **Not chosen:** per-file binary patches (the smallest result, but one patch set per
   version a user may come from), one binary delta of the whole archive, and making the
   macOS signatures reproducible. Reasons under [Mechanism](#1-mechanism).

## What an update downloads today

The updater downloads the app package and, when the engine id differs from the installed
host's, the separate engine package as well (`engine_needs_package_for_host`,
`desktop/src-tauri/src/updates.rs:2828-2853`; a different id always needs the package,
`:2847`). The engine id is a hash of the engine recipe, so an unchanged engine is already
skipped. Between 0.6.0 and 0.6.4 the Mac engine id changed in 0.6.1, 0.6.2 and 0.6.4, not
in 0.6.3 (read from the published `engine-payload.json` files).

Sizes from the live feed (0.6.4, `https://localsr.com/updates/beta.json`, 2026-12-01):

| Edition (platform key) | App package MB | Engine package MB | Both MB | Unpacked MB |
| --- | ---: | ---: | ---: | ---: |
| `darwin-aarch64-mps-native` | 468 | 518 | 986 | 3,149 |
| `windows-x86_64-cuda-native` | 6 | 3,496 | 3,503 | 4,903 |
| `windows-x86_64-cpu-native` | 193 | 308 | 501 | 1,716 |
| `windows-x86_64-directml-native` | 260 | 418 | 678 | 2,347 |
| `linux-x86_64-cpu-native` | 572 | 494 | 1,066 | 1,903 |
| `linux-x86_64-cuda-native` | 3,980 | 3,959 | 7,939 | 9,972 |
| `linux-x86_64-rocm-native` | 6,606 | 6,747 | 13,353 | 21,429 |

Every package except Windows CUDA's installer contains its edition's engine as well
(`prepare_engine_payload.py --target` packs the bundled engine). For the Mac this was
checked byte for byte: `LocalSR.app/Contents/Resources/engine` in
`LocalSR-v0.6.4-beta-macOS-arm64.app.tar.gz` and the files of
`…engine.tar.gz.part-0001` are the same 4,308 files with the same SHA-256
(`release_macos_beta.sh:129-131` builds the package from the signed app's engine). So the
Mac, Linux and Windows CPU/DirectML editions download their engine twice whenever it
changes.

The engine package is one gzip tar (`compresslevel=1`, `mtime=0`, links stored as regular
files, `scripts/prepare_engine_payload.py:256-271`), cut into parts below 1,900 MiB
(`PART_BYTES`, `:48`). A gzip stream has no random access, so nothing of it can be fetched
in pieces.

## Measurements

Run on ddp (CPU) on 2026-12-01. Inputs: the published engine packages of 0.6.0, 0.6.3 and
0.6.4 (Mac) and 0.6.3 and 0.6.4 (Linux CPU), checked against their `engine-payload.json`
digests and unpacked; the published Mac app archives of 0.6.3 and 0.6.4; and two development
Mac engines from this Mac's `next/engines` (`f72f0980`, 11-11, and `a1158def`, 11-21),
copied read-only. For each pair "old → new":

- **today:** the published engine package of the new version.
- **file:** every file whose SHA-256 the old engine lacks, each compressed with zstd -19.
- **CDC n K:** FastCDC chunks of every file (minimum n/4, average n, maximum 4n KiB), SHA-256
  per chunk; the download is every chunk of the new engine that the old engine lacks, each
  compressed alone with zstd -19, plus the chunk index (binary estimate, zstd -19). Chunks
  that occur twice in the new engine count once.
- **patch:** every changed file as `zstd -19 --long=31 --patch-from=<same path in old>`,
  new paths compressed whole.
- **archive patch:** `zstd -19 --long=31 --patch-from=old.tar new.tar`.
- **pack:** all chunks of the new engine at 64 KiB, each compressed alone: what a computer
  without any engine would download from the chunk store.

Downloads in MB:

| Pair | today | file | CDC 16 K | CDC 32 K | CDC 64 K | CDC 128 K | CDC 256 K | patch | archive patch | pack 64 K |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Mac engine 0.6.3 → 0.6.4 | 518 | 238 | 4.6 | 4.3 | 6.3 | 8.6 | 12.8 | 0.8 | 1.2 | 295 |
| Mac engine 0.6.0 → 0.6.4 (three releases skipped) | 518 | 249 | 71.0 | 57.8 | 51.0 | | | 6.2 | | 295 |
| Mac development engines 11-11 → 11-21 (11 new files, 62 MB) | not published | 223 | 20.6 | 19.2 | 20.3 | 21.5 | 24.9 | 12.4 | | 238 |
| Linux CPU engine 0.6.3 → 0.6.4 | 494 | 71.4 | 3.4 | 2.2 | 2.0 | 2.1 | 3.1 | 0.2 | 0.9 | 384 |
| Mac app bundle 0.6.3 → 0.6.4 (with its engine) | 468 | 244 | 12.1 | 11.5 | 13.6 | | | 2.4 | | 303 |

The index is part of each CDC figure: 2.2 MB at 16 KiB, 1.2 MB at 32 KiB, 0.7 MB at 64 KiB
for the Mac engine (15,486 distinct chunks at 64 KiB), 2.8, 1.5 and 0.9 MB for Linux CPU. For
a fresh download, a single zstd -19 `--long` archive is 188 MB (Mac) and 297 MB (Linux CPU),
the 64 KiB pack 295 and 384 MB, today's gzip 518 and 494 MB.

Linux is the easy case: no file is signed again, so only 10 of 4,589 files changed between
0.6.3 and 0.6.4 (`localsr-worker`, 56 MB, and `cv2.abi3.so`, 58 MB, the largest), and 91 % of
the bytes are reused even whole-file. Windows engines are not code-signed either
(docs/releasing.md, Signing) and should behave like Linux; they were not measured.

Why the file level fails on the Mac. Of the 203 files that differ between the published
0.6.3 and 0.6.4 Mac engines, 200 are Mach-O files whose bytes before the code signature are
identical (load-command fields that depend on the signature's size masked); only
`localsr-worker` (65 MB), `_internal/edit/sd-cli` (41 MB) and `_internal/base_library.zip`
(1.4 MB) changed in content. The development pair shows the same: 196 of 198 changed files
differ only in their signature, plus 11 new files (62 MB). Every Mach-O file is signed again
with a new secure timestamp at every release (`codesign --force … --timestamp`,
`scripts/sign_macos_keychain.py:37`), and the
signature sits in the last few KB of the file (6.1 MB in total for the 200 files). File
hashes therefore match only 15 % of the bytes (5.6 % in the development pair). At chunk level
everything but the last chunk of each re-signed file is found again.

Where the CDC bytes go (Mac 0.6.3 → 0.6.4, 64 KiB): 18.7 MB of chunks are missing before
compression, in 203 files: 1.3 MB of `sd-cli`, 1.1 MB of `localsr-worker` (its appended PYZ
keeps unchanged modules byte-identical), 0.8 MB of `base_library.zip`, and one or two
chunks (about 130-290 KB) at the end of each re-signed file. Three releases apart, a new MLX
build changed `mlx.metallib` (147 MB) in nearly every chunk: 133 of the 179 MB missing.

Ranges. With the pack in the order the new engine's files are listed, the missing chunks of
the Mac pair form 141 ranges (45 if gaps up to 256 KiB are merged, at 6.6 MB of extra bytes).

Speed. FastCDC with SHA-256 per chunk over both Mac engines (3.1 GB) took 8 s on one ddp core
(Python with the Cython build of `fastcdc`); the Rust crate is not slower.

## 1. Mechanism

### Options

| Option | How | For | Against |
| --- | --- | --- | --- |
| Whole files by hash | Fetch files whose SHA-256 no installed engine has | Simplest | Fails on the Mac: 238 of 518 MB for adjacent releases, since every Mach-O is signed again |
| Content-defined chunks | Cut files at content-defined boundaries (FastCDC); fetch chunks no installed engine has | Works from any installed engine, any version, any backend; one store per release; the release needs no older release | Index and many small ranges; chunks compress less well alone |
| Per-file binary patches | `zstd --patch-from` (or bsdiff) per changed file against the same file of one older release | Smallest by far (0.8 MB) | One patch set per version a user comes from (N × M); the release must fetch older engines; a user several releases behind, or with any other engine, gets nothing; applying needs the whole old file as reference (up to 1 GB per CUDA library) |
| Binary patch of the archive | `zstd --patch-from=old.tar` | 1.2 MB | Same as above, and the client must rebuild the old archive byte-exactly |
| Reproducible macOS signing | Reuse last release's signed Mach-O when the unsigned bytes, entitlements and identity are equal | Unchanged files become identical, so even file hashes work | Build tooling on the signing path; helps only the Mac; with chunks it saves only the signature chunks (about 15 of 19 MB raw for the Mac pair) |

### Licences

| Library | Licence | Use |
| --- | --- | --- |
| `fastcdc` crate 5.0 (nlfiedler/fastcdc-rs) | MIT | The chunker (module `v2020`), in the app and in the release tool |
| `zstd` crate 0.14 / `zstd-sys` 2.2 (libzstd 1.6) | BSD-3-Clause; `zstd-sys` BSD-3-Clause and BSD-2-Clause (libzstd itself is BSD-3-Clause or GPL-2.0, taken under BSD) | Decompress chunks in the app; compress at release |
| `reflink-copy` 0.1 | MIT or Apache-2.0 | Clone unchanged files (APFS, Btrfs/XFS, ReFS), else copy |
| casync | LGPL-2.1 | Not used: C, Linux-centred, a separate program |
| desync | BSD-3-Clause | Not used: Go; its casync store format (`.caibx`, one file per chunk) needs thousands of files, which a GitHub release cannot hold (1,000 assets) |
| zchunk | BSD-2-Clause | Not used: a C library; the app would parse downloaded headers in C through bindings of our own |
| `qbsdiff` (MIT), `bsdiff` (BSD-2-Clause), `bidiff` (MIT or Apache-2.0) | | Only if per-file patches are added later |

No GPL code. The format is our own and small; the libraries do the chunking and compression.

### Chunk size

64 KiB average (minimum 16 KiB, maximum 256 KiB). On Linux CPU it is the best size for
adjacent releases (2.0 MB; 2.2 MB at 32 KiB, where the index grows). On the Mac 32 KiB is
better for adjacent releases (4.3 MB against 6.3 MB), but 64 KiB is better for a user three
releases behind (51.0 MB against 57.8 MB) and for a fresh download (295 MB against 332 MB),
with an index half as large. Smaller chunks lose because each is compressed alone; larger ones
because a re-signed file's last chunk grows. The parameters are
stated in the index, so a later release can change them without a client change, within the
limits the client accepts (`avg` from 16 KiB to 1 MiB).

### Recommendation

Content-defined chunks. They work for every user whatever version or backend they come from,
including the engine manager's other engines (a Windows CPU user's CUDA engine, 3.5 GB per
changed release today), and each release stays self-contained. Per-file patches would save
another 5 MB per adjacent Mac update; that is not worth a patch matrix, older engines in
every release job, and a second code path. If real updates later show that most users come
from the previous release and bandwidth still matters, patches can be added as a second
source in the same index without changing anything else.

## 2. Trust

### What is signed today

One updater key (`packaging/updates/production.pub`, minisign key id `7BF321301564208A`;
private key in the Mac's Keychain, `scripts/beta_update_signing.py`). Signatures are made by
`tauri signer sign`: minisign with prehashed Ed25519 (`ED`, BLAKE2b-512), one `.sig` per file.
The app verifies with `minisign-verify` (`updates.rs:315-332`, `verify_file` `:926-958`).

- The **release statement v2** (`ReleaseStatement`, `updates.rs:244-261`, `deny_unknown_fields`)
  binds version, channel, edition, backend, kind, protocol, engine id, package size and
  digest, and name, size and digest of the engine manifest and of every engine part. The feed
  itself is unsigned; the app trusts a field only where it equals the statement
  (`verify_statement_for_entry`, `:462-517`) and only for a newer version (`:504-515`).
- Every **downloaded file** has its own signature, size and SHA-256 (`download_file`,
  `:1103-1180`).
- The **engine file list** (`<package>.engine-files.json`, `engine_files.rs`, signed) names the
  engine id, version, OS, architecture, backend, protocol, the package parts, and the path,
  size and SHA-256 of every file. It is bound to the release through the parts
  (`EngineFileList::describes`): the list's parts must be the manifest's, and the manifest
  and parts are in the statement.
- An installation hashes every unpacked file and requires exactly the listed files
  (`install_engine_package_for`, `updates.rs:1016-1062`; `require_listed_files`, `:1065-1075`),
  then checks code files again and runs the protocol handshake in the staging folder
  (`stage_engine_with`, `:3211-3257`), and only then publishes (`StagedEngine::publish`,
  `:3107-3201`). Every later start checks the list's signature and the code files' hashes.

The tar headers (and so the files' permission bits) are covered by the parts' digests. The
file list has no permission bits.

### What is added

One signed file per engine package: the **chunk index**. It binds itself to the file list
by the list's SHA-256, carries what the list lacks (each file's chunks and permission bits),
and the size, offset and two digests of every chunk. The packs are not signed as files: they
are only ever read through chunks whose digests the signed index states. No new key, no new
signing step outside `beta_update_signing.py`.

The proof that a rebuilt engine is the signed one does not change: every file the build
writes is hashed where it lies, and the set of paths, sizes and SHA-256 must equal the signed
file list exactly, before anything in the folder is executed. Chunk digests only decide early
which bytes to accept; the list decides what is installed.

### Files

Per edition with an engine package, beside today's files (`<p>` is the package stem, for
example `LocalSR-v0.7.1-beta-Windows-CUDA-x86_64`):

| File | Size (Mac, 64 KiB) | Signed |
| --- | --- | --- |
| `<p>.engine-chunks.json.zst` | about 1 MB | `.sig`, updater key |
| `<p>.engine-chunks.pack-0001` … | 295 MB, each pack below 1,900 MiB | no; every chunk is checked against the index |

### Chunk index

zstd-compressed JSON. The signature covers the compressed bytes as downloaded; the app
decompresses only after the signature, size and SHA-256 passed, to at most 256 MiB.

```json
{
  "schema_version": 1,
  "engine_id": "windows-x86_64-cuda-<recipe sha256>",
  "version": "0.7.1-beta",
  "os": "windows",
  "arch": "x86_64",
  "backend": "CUDA",
  "protocol_version": 1,
  "file_list_sha256": "<SHA-256 of the exact bytes of <p>.engine-files.json>",
  "chunking": { "algorithm": "fastcdc-2020", "min": 16384, "avg": 65536, "max": 262144 },
  "compression": "zstd",
  "packs": [
    { "name": "<p>.engine-chunks.pack-0001", "size": 1992294400 },
    { "name": "<p>.engine-chunks.pack-0002", "size": 731115210 }
  ],
  "chunks": [
    ["<sha256 of the data>", 65536, 0, 0, 21007, "<sha256 of the stored bytes>"]
  ],
  "files": [
    { "path": "_internal/torch/lib/c10.dll", "mode": 420, "chunks": [0, 1, 2] }
  ]
}
```

- `chunks[i]` = data SHA-256, data size, pack number, offset in the pack, stored size, stored
  SHA-256. A stored chunk is one zstd frame with its content size in the header, level 19.
- `files` lists exactly the paths of the signed file list, in its order; a file's chunk sizes
  add up to the list's size for it. `mode` is `493` (0755) or `420` (0644); Windows ignores it.
- Packs hold the stored chunks back to back, in the order they first occur when the files
  are walked in list order, so the changed parts of one file lie together.
- Limits the app enforces: index at most 64 MiB compressed and 256 MiB decompressed; at most
  4,000,000 chunks, 100,000 files, 64 packs; every pack below 2 GiB; chunk data size from 1
  byte to `max`; stored size at most data size + 1 KiB; per pack, chunks sorted by offset,
  not overlapping, inside the pack; every chunk used by a file; data digests unique;
  `chunking` within the accepted range.

### Feed

The engine object gains two optional fields:

```json
"engine": {
  "id": "…", "manifest": { … }, "parts": [ … ], "files": { … },
  "chunks": { "name": "<p>.engine-chunks.json.zst", "url": "…", "size": 1048576, "sha256": "…", "signature": "…" },
  "packs": [ { "name": "<p>.engine-chunks.pack-0001", "url": "…" } ]
}
```

`EngineUpdate` (`updates.rs:169-194`) has no `deny_unknown_fields`, and the feed types of every
updater since 0.3.0 accept unknown fields (docs/releasing.md, Older releases), so older
updaters ignore both. The release statement, the update manifest (`engine-update.json`) and
the file list do not change: they are parsed strictly by every installed version, including
0.7.0's own (`ReleaseStatement`), and a new field there would refuse the release. Pack sizes
come only from the signed index; pack URLs only from the feed, like every URL today.

### Sequence

```
App (0.7.x)                               Feed, GitHub                      Disk
check_update ─── GET beta.json ─────────────▶
  statement v2 verified (unchanged); new engine id → engine needed
download_update
  app package: as today (full)
  GET engine-update.json, engine-files.json, engine-chunks.json.zst (+ signatures) via download_file
  check  list.names(id, os, arch); list.describes(manifest);
         manifest parts = statement's engine parts (name, size, SHA-256)
         index: signature, size, SHA-256 → decompress ≤ 256 MiB → strict parse → limits;
                file_list_sha256 = SHA-256(list bytes); identity = list's; paths = list's
  scan   installed engines (read only) ──────────────────────────────────▶ have[chunk] = (file, offset)
  plan   missing chunks → ranges per pack (merge gaps < 16 KiB)
  GET pack ranges, 4 at a time ─────────▶ 206 + exact Content-Range
         ──▶ updates/engine-chunks/<id>/<pack>.cache, at the pack offsets
         per chunk: SHA-256(stored) ✓ → zstd decode, at most data size ✓ → SHA-256(data) ✓
  build  updates/engine-delta/<id>/engine/<path>: new files only; clone or copy files whose
         digest an installed engine has; else write chunks (local ones hashed again as read);
         chmod from the index; fsync files and folders
         hash every written file → must equal the signed list (no file more or less)
  status "downloaded"
install_checked (order unchanged)
  stage_engine_with(next_root, id,
      unpack = rename updates/engine-delta/<id>/engine → engines/.import-<uuid>/engine,
               hash every file again → (files, list),
      handshake)          require_listed_files ✓  verify_engine_directory(Code) ✓  handshake ✓
  StagedEngine::publish   (unchanged: .previous-<id>, .pending-start.json, renames)
  app package install     (unchanged)
Any failure before "downloaded": remove engine-delta/<id>, download the full parts (today's path)
```

The engine manager (`install_engine_for`, `engine_manager.rs:876`) uses the same download and
build, then the same `stage_engine_with` (`:1075`).

The second hash at install is what makes the build folder safe to keep between download and
install: the folder lies in the user's profile, and the installation trusts only what it
hashes in the staging folder, as `install_parts` does today (`engine_payload.rs:487`).

### Local sources

Read only, in this order: the installed engine the host runs for this backend, the other
installed engines of this OS and architecture that have a signed list, and the engine beside
the app (`Contents/Resources/engine`, the install folder's `engine`). Only real folders and
regular files (`real_engine_directory`, `plain_engine_metadata`); links are skipped. A file
whose SHA-256, from its engine's signed list, equals a wanted file is cloned whole (and
hashed when written, like everything); the others are cut into chunks with the index's
parameters and hashed. Cloning uses `clonefile` on APFS, `FICLONE` on Btrfs and XFS,
block cloning on ReFS, else a copy (`reflink-copy`). Never hard links: two engines must not
share files, because the backup, rollback and recovery steps assume each engine folder is its
own (`EngineSwap::rollback`, `updates.rs:3075-3101`).

A chunk read from a local file is hashed again as it is copied; if it no longer matches, it is
fetched from the pack instead. A chunk found nowhere locally always comes from the pack. So a
changed or vanished local engine costs bytes, never correctness.

### HTTP

- The engine manager's client and redirect policy (`engine_manager.rs:177-193`): HTTPS only,
  at most 10 redirects, hosts allowed as for every download.
- GitHub answers `releases/download/…` with a redirect to a signed
  `release-assets.githubusercontent.com` URL valid for about 55 minutes, serves single ranges
  with `206` and refuses multi-range requests with `501` (tried 2026-12-01). So: one range per
  request, the redirect resolved once per pack and reused until a `403` or its expiry, then
  resolved again.
- A response must be `206` with a `Content-Range` equal to the request and a total equal to
  the pack size in the index, and is read up to the range length only. A `200` (the server
  ignored the range) is closed at once and counts as a failure: never stream 1.9 GB for a
  50 KB range.
- At most 4 requests at a time. Merging gaps up to 256 KiB would cut the Mac pair's 141
  requests to 45 but double the bytes, so only gaps below 16 KiB are merged, and the gap
  grows only if a plan would need more than 2,000 requests.

### Downgrade, replay and mix-and-match

- **Version:** the statement still decides (strictly newer, `updates.rs:504-515`).
- **Another release's index:** its `file_list_sha256` or identity differs from this release's
  list → refused.
- **Another build's list with the same engine id** (a rebuild of the same recipe has other
  bytes): the list's parts must equal the manifest's, and the manifest's parts the
  statement's. The delta path checks this explicitly, since it downloads no parts.
- **Chunks from another pack or release:** every chunk is addressed by digest in the signed
  index; wrong bytes fail the stored digest before decoding.
- **Changed local engine:** the per-chunk check and the final per-file hash.
- **Withheld updates (freeze):** unchanged; out of scope as today.

### Failure modes

| Event | What happens |
| --- | --- |
| Cancel, lost connection, app quit | The cache keeps what arrived. The next attempt checks every needed chunk in the cache (stored digest) and fetches only the rest. No journal: the check is the journal. The build folder is removed and rebuilt. |
| Power loss during the build | `updates/engine-delta/<id>` is removed at the next download; the installed engines were never touched. |
| Power loss during install | As today: the staging folder is `engines/.import-<uuid>` (`remove_abandoned_engine_staging`, `engine_manager.rs:1787`), and publish, rollback and recovery are unchanged. |
| Disk full | Checked before: free space for the missing stored bytes, the unpacked engine and 256 MiB (clones may save space, which is not counted). A write that fails anyway removes the build folder and reports the error; the full path then asks for its own space as today. |
| Corrupt range or chunk | Fetched again once; a second failure ends the delta attempt for this engine id in this session and falls back to the full parts. |
| Server ignores ranges or the packs are missing | Fall back to the full parts. |
| Index or list invalid | Fall back to the full parts (the full path then refuses a bad list, as today). |
| Rebuilt engine differs from the list | Should not happen; refused before it runs, build folder removed, fall back to the full parts. |
| Handshake fails | As today: the staged engine is not published and the update stops. |

A delta failure never blocks an update: the fallback is the code path every version uses today.

## 3. Compatibility and release

### Older updaters

- `OLDER_RELEASES` (`scripts/upgrade_check.py:49-58`) keep downloading the full parts; the feed
  fields they read are unchanged. `upgrade_check.py` runs as before.
- A 0.7.x updater uses chunks only when the entry names `chunks` and `packs` and the index
  verifies; otherwise the full parts.
- New check in `upgrade_check.py`: for each target it already checks, take the previous
  release's published engine as the only local source and install this release's engine
  through the chunk path with this release's host code (signed with the disposable key):
  the result must equal the signed list and start. A second run with no local source must
  give the same engine from packs alone.

### Release workflow

- **Tool:** a Rust binary in the host's workspace, `desktop/src-tauri/src/bin/engine_chunks.rs`,
  using the same module as the app (so the release and the app cut chunks identically):
  `engine-chunks build --engine <dir> --files <p>.engine-files.json --out <dir>` writes the
  index and packs. Not shipped in the app.
- **Mac:** `release_macos_beta.sh`, after "signed engine payload": build, sign the index with
  `beta_update_signing.py sign`. Needed only from step 2 on (see below); in 0.7.x the Mac
  takes its engine from the app archive.
- **Windows and Linux:** `windows-installers.yml` and `linux-appimages.yml`, after
  `prepare_engine_payload.py` (`:195-198`, `:226`): build the index and packs; attach them
  with the other engine files (`attach` jobs, `:391` and `:345`). `check_desktop_architecture.py`
  requires the step.
- **Signing:** `beta_update_signing.py platforms` checks the index against the edition's file
  list and signs it with the other files, and writes `chunks` and `packs` into the feed entry.
- **Verification:** `verify_prepared_release.py` decodes every pack, checks every chunk's two
  digests, rebuilds every file from the index and compares it with the signed list, and
  checks the limits above. Python needs `zstandard` (BSD-3-Clause) for this; the chunker is
  not needed to verify.
- **Cost:** zstd -19 per chunk. Cutting and compressing the Mac engine (1.6 GB) took about
  20 s on 8 busy ddp cores; scaled, a CUDA engine (10 GB) needs about 5 minutes on a 4-core
  runner and ROCm (21 GB) about 10. A lower level would cost bytes, not correctness.

### GitHub limits and hosting

A release may have 1,000 assets, each below 2 GiB, with no limit on total size or bandwidth
(GitHub docs, "About releases"). 0.6.4 has 96 assets. The chunk store adds an index and its
signature per edition (14) and the packs: 1 each for Mac, Windows CPU, DirectML and Linux CPU,
2 for each CUDA engine, 3-4 for ROCm (packs measured at 57-78 % of the gzip parts), so about
27 assets in all, near 125. The packs repeat the
engines' size once more per release (Mac: 295 MB beside 518 MB).

No other hosting is needed. The URLs are outside every signature, so the packs can move to
another HTTPS host later without a change in the app. Where to host is the owner's decision;
GitHub Pages (localsr.com) is no place for packs (1 GB per site).

## 4. The app package

The Mac app archive is the host (28 MB), small resources and the engine. Measured with the
whole `LocalSR.app` of 0.6.3 → 0.6.4: 13.6 MB with 64 KiB chunks (11.5 at 32 KiB), 2.4 MB as
per-file patches, against 468 MB.

It stays whole in 0.7.x, because on macOS the Tauri updater installs it:
`Update::install` verifies the archive's signature again and unpacks the `.tar.gz`
(tauri-plugin-updater 2.14.1, `updater.rs:921-925`, `:1486`), and `install_package` hands it
the verified bytes (`updates.rs:3638-3669`). A chunked app needs one of:

- **An installer of our own for the bundle**, as the AppImage already has: a signed list of
  the bundle's files, the new bundle built beside the old one, `codesign --verify --deep
  --strict` and a Gatekeeper assessment, an atomic swap (`renamex_np` with `RENAME_SWAP`, as
  Tauri does), rollback, and the administrator prompt when `/Applications` is not writable.
- **A byte-exact archive rebuilt by the app**: tar and gzip from fixed code, with a second
  signature for that form. Any change in the compressor between the release and an older app
  breaks it (caught by the signature, then a full download), and the app has to compress
  1.6 GB again on the user's computer before Tauri takes it, whole, in memory.

The first is the sound one. It is the later step 2; together with the engine (which the app
would then take from the new bundle) a Mac update becomes about 14 MB.

Windows installers (NSIS) and AppImages stay whole. With chunks their engine copy becomes
small, so a Linux CUDA update goes from 7.9 GB to 4.0 GB plus the engine delta, and Windows
CUDA from 3.5 GB to 6 MB plus the delta. An AppImage is squashfs, whose blocks are
compressed per file; a chunked AppImage may work well, but has to be measured first.

## 5. Plan

### Step 0, 0.7.0: the Mac engine from the app archive (about 2 days)

Only the app changes.

- `download_update`: on macOS, when the engine is needed and its backend is the host's
  (`mps`), download the manifest and the file list but not the parts. After the app archive
  passed its checks, read it once more as a stream: every entry under
  `<bundle>/Contents/Resources/engine/` must be a regular file (folders allowed) with a safe
  path, and the paths, sizes and SHA-256 must equal the signed list (which must name this
  engine and host, describe the manifest, and whose manifest parts must equal the
  statement's). If anything differs, download the parts as today.
- `install_checked`: read the archive with `read_verified` once, before the engine is
  prepared (today this happens in `install_package`, `updates.rs:3638`); extract the engine
  from those verified bytes into the staging folder inside `stage_engine_with`; then the
  unchanged checks, handshake and publish; then hand the same bytes to the Tauri updater.
  The archive is in memory today already.
- Release gate: `verify_prepared_release.py` checks that the Mac app archive's engine equals
  the signed list, so the fallback stays for accidents.
- Measured result: 986 → 468 MB per Mac update with a changed engine (−53 %).

**As built.** `app_archive_engine::check` (download) and `app_archive_engine::unpack`
(install), called from `updates::download_engine` and `prepare_update_engine_for`
(`EngineFrom::AppArchive`); `engine_source_for` picks the source (macOS, `native`, the
engine of the app's own backend, not refused in this session). The list and the manifest are
read by `verified_engine_list`, which the parts path now shares. As planned, only regular
files and folders are taken: every link in the engine folder is refused, wherever it points
(the Tauri bundler copies the engine into the app following links, and w/070-pkgdedupe
collapses PyInstaller's links into real files, so a release holds none; if one ever did, the
update takes the parts). One addition: an archive whose engine turns out at install not to be the
signed one (a difference found before the handshake) falls back too: nothing is published,
the engine id takes the parts until LocalSR quits, and Software Update offers the download
again, which fetches them. A failure of the disk (a full volume, a write or sync error) does
not: it only stops the update (`app_archive_engine::is_mismatch`), so freeing space does not
leave the session on the larger download. The release gate checks the archive by the same rules
(`verify_prepared_release.app_archive_engine`).

Measured with this code on the published 0.6.4 Mac release (app archive, engine manifest
and part, digests as published; the list `prepare_engine_payload.py` writes for that package,
660,048 bytes, since 0.6.4 published none; everything signed with the test key; the ignored
test `a_published_mac_app_archive_holds_its_engine_package`, 2026-12-01): `check` and
`unpack` accept the archive's engine, 4,308 files and 1,558,890,973 bytes, equal to the list.
A Mac update with a changed engine downloads 468,532,386 bytes instead of 986,213,756
(−52.5 %). The release gate gives the same answer on the same files. Speed was measured only
in an unoptimized test build (check 52 s, unpack and hash 61 s, both dominated by
debug-mode hashing); Python reads the same archive and hashes its engine in 3 s, so a release
build should take seconds.

#### Threats (for the safety review)

The attacker controls everything the update downloads (the feed, every file, the network
and the CDN) but not the updater key, and not the user's account (a process running as the
user can replace the app directly; out of scope, as for every update). What it could try
with step 0, and why each is refused:

1. **A changed app archive.** Its size and SHA-256 must be the signed statement's, and its
   minisign signature must verify with the compiled key. That is checked over the very bytes
   the download check parses (`SignedReader`; its answer counts only after `finish`) and
   over the bytes the install unpacks and hands to Tauri (`read_verified`, read once).
2. **A real signed archive of another release or edition.** The statement binds version
   (strictly newer), channel, edition and the archive's digest; another archive's digest is
   not this statement's.
3. **A signed file list of another release, engine or build.** The list must verify with
   the key, name this engine id, OS, architecture and protocol, and describe the manifest
   (its parts, file count, size, backend). The manifest's digest is in the statement, and
   since no part is downloaded its parts must equal the statement's parts
   (`signed_list`): a rebuild of the same recipe has other parts and is refused. An older
   list of the same build could only name the same files.
4. **A changed manifest.** Its digest is in the statement and it is signed itself.
5. **An archive whose engine differs from the list** (only by a release mistake, since the
   archive is signed): one file changed, missing or extra is refused by the comparison
   every engine install makes (`require_listed_files`), at download and again at install,
   and the update takes the parts.
6. **Links.** A link in the engine folder that leaves it could pull any file of the app or
   the computer into the engine under a listed name (the list's digest would have to match,
   so only files the release itself made). Every link, symbolic or hard, is refused, and so
   are special files; the copy writes new regular files only, with `create_new`, into a new
   staging folder.
7. **Paths.** `..`, absolute paths, a second bundle, a name repeated in another case (one
   file on a case-insensitive volume) and anything but a folder above the engine (a linked
   `Resources`) are refused before a byte is written. Entries outside the engine folder are
   the rest of the app, which the Tauri updater installs as today; none of them reaches the
   staged engine, which is written only from entries under the exact engine path.
8. **Size.** At download the raw bytes are bounded by the signed size and the engine's
   decoded bytes by the list's total; at install by the manifest's size and file count,
   after a check of the free space for the whole engine.
9. **Files changed between download and install** (only by the user's own processes): the
   download check grants nothing. The install reads the archive once, verifies those bytes,
   unpacks from them, hashes every written file where it lies and compares it with the
   list; `stage_engine_with` hashes the code files again; only then the handshake runs, in
   the staging folder, and only then `publish` swaps the engine in. The same verified bytes
   go to Tauri.
10. **Forcing the slow path or a loop.** Any mismatch, withheld file or error only costs the
    parts download, as before; one refusal per engine id lasts the session, so there is no
    loop. Only a mismatch of the archive with the signed list or an unusable layout counts as
    a refusal; a full disk or a failed write does not. Withholding every update (freeze) is
    out of scope, as today.
11. **Parser differences between the release gate and the app** (security review, 2026-12-01).
    The gate reads the archive with Python's `tarfile`, the app with the tar crate. Python's
    `isreg()` takes contiguous and GNU sparse entries, and decodes bsdtar's sparse form (a
    regular entry under a made-up `GNUSparseFile.0/` name with a PAX map) back to the real
    name; the crate does neither. A sparse engine file would pass the gate, and every Mac
    update would then download the engine twice. Now: `release_macos_beta.sh` writes the
    archive with `--no-read-sparse` (the only archive the app parses that a script builds
    with `tar`; the engine package is written by Python's `tarfile`, which writes none), the
    gate accepts only plain regular, non-sparse entries, and the app's own reader can be run
    on the built folder (the ignored test, a release checklist step: `docs/releasing.md`;
    not a script step, since it builds the app's Rust and the release script cannot be
    exercised in a test).
    The gate also compares each engine file's permission bits with the engine package's,
    because the signed list has none and the engine takes those of the archive it is
    unpacked from: a worker or helper with another mode in one archive would fail the
    handshake in every session and never fall back.
12. **Parity of the copy with the parts path.** Folders are made one at a time and each must
    be a real folder (a link planted in the staging folder by a process of the same user
    cannot redirect a write; `unpack_in` checks the same for the parts), and the archive is
    read with `set_overwrite(false)`, so two names that APFS holds as one (a composed and a
    decomposed accent, which the case-folding check does not see) cannot make the second
    entry delete the first after it was hashed. The parts path had the same gap and has the
    same one-line fix.
13. **Unbounded reads in the download check.** The check stops at the first file beyond the
    list's count (an archive of empty files no longer grows the table without end). The tar
    crate reads GNU long-name and PAX headers whole and has no limit to set, so a huge header
    in an archive swapped on disk by a process of the same user between the download and the
    check could still use memory; the archive was verified by the download just before, so no
    network attacker reaches this, and the install reads only the verified `Vec`.

What the reviewers should check in particular: the nine points under
[What the safety review must check](#what-the-safety-review-must-check) that apply to step 0
(1, 2, 3, 5, 7, 8 and 9), and that `engine_source_for` can only pick the app archive on
macOS for the app's own backend.

### Step 1, 0.7.0: the chunk store for engine packages (about 10-11 days)

| Part | Days |
| --- | ---: |
| Shared chunk module (FastCDC parameters, index types, strict validation) | 1 |
| Release tool, workflows, signing, feed fields, `verify_prepared_release.py` | 2.5 |
| Local scan, planner, range fetch with cache and resume, redirect reuse | 2.5 |
| Build folder (clone or copy, modes, fsync, final hash), adoption at install, fallback, engine manager | 2 |
| Tests (below) | 2 |
| Docs (`updates.md`, `releasing.md`) | 0.5 |

Applies to Windows and Linux engine packages and the engine manager. Not to the Mac in 0.7.x
(step 0 already gives it the engine for free). The updater that downloads deltas must already
be installed: an app with step 1 gets its first delta from the release after it. If step 1
ships in 0.7.0, 0.7.0 → 0.7.1 is the first delta; if it slips to 0.7.1, the first is 0.7.1 →
0.7.2.

### Later

- **Step 2: the Mac app bundle** through the chunk store and an installer of our own
  (about 6-8 days plus its own review). Mac updates of about 14 MB.
- **Reproducible Mac signatures** (about 2 days): only if file-level identity becomes useful
  (it would let step 2 clone most of the bundle instead of rebuilding it).
- **AppImage as chunks**: measure first.
- **Per-file patches as a second source**: only if real updates show the 5 MB matter.

### Tests

Each behaviour gets a test that fails before the change and passes after it.

- Index: every limit and binding refused when broken (one test per rule); a fuzz target for
  the parser and validator.
- Planner: chunks found locally are not fetched; duplicates fetched once; ranges merged only
  below the gap; the request cap.
- Fetch (loopback server): `206` with a wrong `Content-Range`, a `200` instead of `206`, a
  truncated body, a corrupt stored chunk, a chunk that decodes larger than stated, an expired
  redirect (`403`) → resolved again; cancel and resume use the cache.
- Build: a local source that changes between scan and copy; a link planted in the build
  folder; a missing file; one byte different in one rebuilt file → refused, fallback taken;
  modes set from the index.
- Crash safety: `update_storage::fault` points at every step of fetch, build and adoption, in
  the style of the existing crash tests: afterwards one working engine, no stray folders.
- End to end: the published 0.6.4 Linux CPU and Windows CUDA engines as local sources, this
  release's engine as target, served from `127.0.0.1` (`LOCALSR_TEST_UPDATE_CONFIG`).
- Upgrade check: the new delta check in `upgrade_check.py`, in the Windows CUDA and Linux CPU
  jobs and in `release_macos_beta.sh`.
- Step 0: an archive whose engine differs in one file, has an extra file, a link or an
  unsafe path → parts downloaded; an archive changed on disk after download → install
  refused, as today.

### What the safety review must check

Both steps change the update-trust path, so the thorough safety review applies (a first
reviewer for up to three rounds, then a second, independent one once), after the tests pass
on real engines. The reviewers get this
document, the diff and the test output, and check in particular:

1. Nothing in a build or staging folder is executed, loaded or handshaken before the full
   per-file comparison with the signed list.
2. The files returned to `stage_engine_with` are hashed from the staged folder, never copied
   from the index or list.
3. The list is bound to the statement when no parts are downloaded (manifest parts =
   statement parts), and the index to the list (`file_list_sha256`, identity, paths).
4. The decoder only sees stored bytes whose digest matched, with output bounded by the data
   size; the index decompression is bounded.
5. Paths from the list are created only inside the build folder, with `create_new`, no links
   followed, as in `install_parts`.
6. Local sources are opened read-only; nothing is linked, moved or deleted in an installed
   engine.
7. Every failure before publish leaves the installed engines and app as they were and falls
   back to the full parts; no fallback loop.
8. Older updaters: the statement, update manifest and file list are byte-for-byte what
   today's tooling writes; `upgrade_check.py` passes for every tag in `OLDER_RELEASES`.
9. Step 0: the bytes extracted at install are the bytes `read_verified` verified, and the same
   bytes go to the Tauri updater.

## Risks

- **Mistakes in a new parser of downloaded data.** The index is signed and the chunks are
  checked before decoding, so an attacker needs the signing key; the remaining risk is our
  own bug, which the fuzz target and the final file-list comparison cover.
- **Many small requests to GitHub's CDN.** 141 for the Mac pair; a CUDA engine with a new
  Torch may need thousands. Undocumented limits could slow or stop it; then the fallback is
  the full download, and the request cap and gap merging bound it.
- **Big real changes stay big.** A new Torch or CUDA build changes most bytes of the large
  libraries (MLX's macOS 14 build changed 133 MB of 147). Chunks do not help there; the
  download is then near the pack size, still below today's gzip (295 against 518 MB on the
  Mac).
- **Install-time hashing of large engines.** The second hash at install reads the whole
  engine (10 GB for Linux CUDA); today's install already hashes every unpacked file, so the
  time stays about the same.
- **Disk.** The build folder plus the cache is about the unpacked engine plus the delta,
  slightly more than today's parts plus the unpacked engine at install.
- **Two code paths.** The full path stays and is still the one older releases use; every
  release still has to pass both (`upgrade_check.py`).
- **The pkgdedupe change** (w/070-pkgdedupe) moves the Mac's libraries and rewrites their load
  paths. The first release after it has a larger Mac delta; chunks find moved files by
  content, so it costs bytes only once.

## Open questions for the owner

1. Ship step 1 in 0.7.0 (about two more weeks with the review), or step 0 in 0.7.0 and step 1
   in 0.7.1?
2. Hosting: the packs on GitHub releases (about 27 more assets and the engines' size again per
   release), or on a host of his own?
3. How Software Update shows the size: the full size at the check and the real size once the
   plan is made, or the plan already at the check (a few seconds of scanning)?
4. Step 2 (the Mac bundle installer) after 0.7.0?
