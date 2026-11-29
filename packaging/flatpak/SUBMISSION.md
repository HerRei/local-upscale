# Flathub submission: com.localsr.LocalSR

Status: prepared, not submitted. Nothing here was built (this Mac cannot build Flatpaks);
`.github/workflows/flatpak.yml` builds and lints it in CI.

## What is in this folder

| File | Purpose |
| --- | --- |
| `com.localsr.LocalSR.yml` | The manifest (GNOME 51 runtime) |
| `cargo-sources.json` | Generated from `desktop/src-tauri/Cargo.lock` with flatpak-builder-tools `flatpak-cargo-generator.py` (commit 9d86d33) |
| `node-sources.json` | Generated from `desktop/package-lock.json` with `flatpak-node-generator --no-playwright-browsers npm` |
| `com.localsr.LocalSR.metainfo.xml`, `.desktop`, `icons/` | AppStream, menu entry, 256 and 512 px icons (resized from `packaging/icons/LocalSR.png`) |

Regenerate the two sources files whenever `Cargo.lock` or `package-lock.json` changes:

```
python flatpak-cargo-generator.py desktop/src-tauri/Cargo.lock -o packaging/flatpak/cargo-sources.json
flatpak-node-generator --no-playwright-browsers -o packaging/flatpak/node-sources.json npm desktop/package-lock.json
```

## Decision: build from source, except the engine

Flathub's rules ([requirements](https://docs.flathub.org/docs/for-app-authors/requirements)):

- "All source available submissions must be built entirely from source code."
- "Binary or precompiled files must not be present in the submission pull request."
- "There is no network access during the build process."
- "Exceptions may be granted to well-known vendors on a case-by-case basis" and "the use of
  niche tooling or uncommon build setups may not constitute grounds for an exception."
- "Non-redistributable sources must use extra-data source type"; for redistributable
  upstream code "there is generally no need to use extra-data".

So repackaging LocalSR's signed Linux release (the `.deb` or AppImage, as in the second
manifest of [Tauri's Flatpak guide](https://v2.tauri.app/distribute/flatpak/)) is the path
Flathub is least likely to accept for an MIT app: the rule is source builds, and the
exception is for well-known vendors. Tauri's own guide gives the source build for Flathub
(cargo and node sources from flatpak-builder-tools, GNOME runtime, Rust and Node SDK
extensions), and that is what the manifest does for the host.

The engine is the problem. `scripts/build_tauri_preview.py build_worker` freezes Python 3.11
with PyInstaller, PyTorch, an FFmpeg and PyAV built from pinned LGPL sources
(`packaging/ffmpeg/build_lgpl_media.py`), OpenCV built without FFmpeg, and a
stable-diffusion.cpp edit runtime (`scripts/build_edit_runtime.py`). Those scripts download
sources, which Flathub's builders forbid, and the project's own CI gives the AppImage job 330
minutes (`linux-appimages.yml`). PyTorch from source is not something the Flathub builders
can do. I found no Flathub app that ships PyTorch and no ruling on pip wheels; the closest
sources are [a forum thread on a PyTorch source build](https://discourse.flathub.org/t/pytorch-and-yaml-file-in-download-stage/2785)
and [the 2019 flatpak list thread on TensorFlow](https://lists.freedesktop.org/archives/flatpak/2019-May/001565.html),
which prefers source builds and allows redistributable binaries.

The manifest therefore builds the host from source and takes the engine as one pinned,
SHA-256-checked archive from LocalSR's own GitHub release (`localsr-engine` module). The
pull request contains no binary; the archive is MIT-licensed redistributable code with its
sources published (`...-Linux-CPU-source-and-notices.tar.gz` on the same release). Expect the
reviewers to ask about this; the answer is in the PR text below. If they refuse, the fallbacks
are: (a) a hash-pinned wheel build of the engine from `requirements/locks/linux-x86_64-cpu.txt`
(needs Python 3.11 and the project's LGPL media runtime rebuilt in the manifest: large work,
untested), or (b) `extra-data` for the engine (installs it on the user's machine; Flathub
documents it for non-redistributable sources only).

## Permissions

| Permission | Why |
| --- | --- |
| `--share=network` | Models, and the files the Model library lists, are downloaded on first use |
| `--share=ipc`, `--socket=wayland`, `--socket=fallback-x11` | Window; the linter requires `ipc` with X11 |
| `--device=dri` | WebKit rendering and GPU access |

No `--filesystem`. Tauri's dialog plugin uses `rfd` with the `xdg-portal` feature (checked
in `tauri-plugin-dialog-2.8.4/Cargo.toml`), so file and folder pickers go through the
FileChooser portal, and files dropped from a file manager arrive through the document portal.
No tray permission: the tray is switched off inside a Flatpak. The single-instance D-Bus name
is derived from the app ID (see below), so no `--own-name` is needed. Static permissions "must
be kept to an absolute minimum" and "applications should rely on XDG Portals" (same page).

Results go to the app's own data folder (`~/.var/app/com.localsr.LocalSR/data/LocalSR/Output`)
until a folder is picked through the portal; the Desktop default of the other editions is
outside the sandbox.

## Host changes (all inside `desktop/src-tauri/src/`)

- `distribution.rs`: `is_flatpak()` (`FLATPAK_ID` or `/.flatpak-info`); `managed_by_store()` is
  now also true in a Flatpak. That switches off the in-app updater, the update check, the
  downloadable GPU engines (the engine manager reports `supported: false`) and the
  `LOCALSR_WORKER` override. The status says "provided together through Flathub" and the
  button opens `https://flathub.org/apps/com.localsr.LocalSR`.
- `updates.rs`: status carries `store_name`; the UI (`UpdatePanel.svelte`) names Flathub.
- `lib.rs`: single-instance plugin uses the Flatpak app ID as its D-Bus name.
- `tray.rs`: no tray in a Flatpak. `integrations.rs`: file-manager and menu installs refuse.
- `paths.rs`: results default to the app data folder in a sandbox.

GPU engines (CUDA, ROCm) are not offered: Flathub reviewers do not like executables downloaded
at run time, and the Flatpak could not use them without matching host drivers anyway. Users who
need them use the AppImage. A GPU Flatpak extension is a later project.

## PR text (for flathub/flathub, base branch `new-pr`)

Title: `Add com.localsr.LocalSR`

> LocalSR is a free MIT desktop app that upscales and restores photos and video on the user's
> computer. Source: https://github.com/HerRei/local-upscale, site: https://localsr.com.
>
> The Tauri host and Svelte UI are built from source offline (cargo and node sources from
> flatpak-builder-tools). The inference engine is a frozen Python/PyTorch program whose build
> downloads and compiles an LGPL FFmpeg, OpenCV and stable-diffusion.cpp and takes hours, so it
> cannot be built offline on Flathub's builders. It is installed from the project's own release
> archive, pinned by URL and SHA-256, with its corresponding sources published on the same
> release. I know this is an exception to the build-from-source rule and ask for it, or for
> guidance on a better way.
>
> Permissions: network (model downloads), wayland/x11, ipc, dri. No filesystem access; files
> come through portals. In the sandbox the in-app updater and downloadable GPU engines are off.
>
> I wrote and checked this submission myself.

(Flathub's [submission page](https://docs.flathub.org/docs/for-app-authors/submission) says PRs
with "excessive AI-generated content may be closed without a review" and points to a generative
AI policy. Read that policy and write the PR text in your own words.)

## Converting the manifest for Flathub

1. After 0.7.0 is released and tagged, replace the `dir` source of the `localsr` module with
   ```
   - type: git
     url: https://github.com/HerRei/local-upscale.git
     tag: v0.7.0-beta
     commit: <full sha of the tag>
   ```
   and the engine `url`/`sha256` with the 0.7.0 release's CPU engine (host and engine must be the
   same version; the manifest still pins 0.6.3's engine). The host build uses the repository's
   `packaging/flatpak/` files, so tag after these are merged.
2. Copy the manifest, the two sources files, the metainfo, the desktop file and `icons/` into the
   PR's root (Flathub wants the manifest and its files at the top level; fix the `install` paths).
3. Add the 0.7.0 `<release>` to the metainfo with its date (not in the future) and replace the
   macOS screenshots (below).
4. Run `flatpak-builder-lint manifest`, `appstream` and `repo` locally or take the CI run.

## What the owner does in the browser

1. Build check: dispatch **Flatpak build and lint** (Actions tab, on the branch); read the lint
   output and the "engine is in place" step.
2. Read Flathub's [requirements](https://docs.flathub.org/docs/for-app-authors/requirements) and
   [submission](https://docs.flathub.org/docs/for-app-authors/submission) pages again.
3. Fork `flathub/flathub` on GitHub (a GitHub login is needed; no Flathub account exists yet),
   clone the fork's `new-pr` branch, create a branch `com.localsr.LocalSR`, add the files, open the
   PR against `new-pr` (never `master`), title `Add com.localsr.LocalSR`. Answer reviewers; comment
   `bot, build` when asked.
4. After approval: enable 2FA on GitHub and accept the invitation to the new
   `flathub/com.localsr.LocalSR` repo within one week.
5. Verification ([docs](https://docs.flathub.org/docs/for-app-authors/verification)): `com.localsr`
   is not a GitHub-style ID, so it is verified by website. Log in to flathub.org with GitHub, open
   the app's Developer page, start verification, copy the token, and publish it as a line in
   `https://localsr.com/.well-known/org.flathub.VerifiedApps.txt` (HTTPS, redirects are followed;
   comment lines start with `#`). Not created yet. The DNS alternative is a TXT record at
   `_flathub.localsr.com`.

## Open points

- Screenshots: the only public desktop pictures are `https://localsr.com/press/localsr-window.webp`
  and `.../localsr-model-library.webp`, captures of v0.2.0-beta on macOS (traffic-light buttons
  visible). The 0.7.0 images (`assets/pro/app-070-*.webp`) are held on the site. Replace them with
  Linux screenshots of 0.7.0 before submitting; screenshots must be direct links that stay up.
- The release list in the metainfo stops at 0.6.3-beta; add 0.7.0-beta at release.
- Dock icon and window grouping: the `.desktop` has no `StartupWMClass` because the Tauri window
  class is unknown; check in a real session and add it if the icon is generic.
- Optional external FFmpeg (H.264 and similar on Linux) cannot reach the host's `ffmpeg` from the
  sandbox, and the in-app install hint (`apt install ffmpeg`) would mislead. Not changed.
- The engine is an x86_64 build from Ubuntu 22.04; it has not been run on the GNOME 51 runtime.
  The CI step only checks that the files are in place. Run it once on a real machine.
- `node-sources.json` lists every platform's optional packages (about 250 files); the build only
  uses the Linux x64 ones. Trimming is possible but was not needed.
- Trademark and license: the name "LocalSR" is the project's own; third-party model licenses are
  shown in the app, not in the metainfo.
