# Lightroom Classic and Photoshop plugins

Status: built for 0.7.0, not yet tried inside Lightroom Classic or Photoshop (neither is
installed on the development machine, and no Adobe account was created). The
[verification section](#what-was-and-was-not-verified) lists what the tests cover and what
only the Adobe apps can show. User guide: [adobe-plugins.md](../adobe-plugins.md).

## Goal

The smallest round trip that is useful: the user picks photos in Lightroom Classic (or has a
document open in Photoshop), picks a LocalSR recipe or preset, LocalSR opens with those
files and runs them, and the results come back (Lightroom: imported and stacked with the
original; Photoshop: a new document or a layer). Free, no account, no cloud, nothing new
for the user to learn inside LocalSR.

## How the others do it

- **Topaz Photo** installs two Lightroom Classic integrations with the app: File > Plug-in
  Extras > Process with Topaz Photo (RAW route) and Edit In (external editor, for non-RAW
  files, either an edited copy or the original). Photoshop and Affinity plugins exist as
  well. Topaz's own page says the edited image comes back stacked on the original; a user
  report says it lands after it. <https://docs.topazlabs.com/topaz-photo/plugins/lightroom-classic>
- **DxO PureRAW** has a Lightroom Classic plugin with three File > Plug-in Extras commands;
  the processed DNGs are added to the catalog by the plugin, in a "DxO PureRAW" collection set.
  <https://petapixel.com/2026/04/09/dxo-pureraw-6-the-ultimate-beginners-guide/>
- Neither company documents its internals. What is public is the user-visible shape, and
  that is what we copy: a menu command in the host, the app does the work, the result is
  added to the catalog or opened as a document.

## What LocalSR already had

`launch.rs` turns the command line into a `LaunchIntent` (files, `--preset`, `--recipe`,
`--auto-start`); the single-instance plugin hands a later launch to the running window, and
macOS opens documents through `RunEvent::Opened`. `integrations.rs` installs Finder, Explorer,
Dolphin and Nautilus actions that all end in this command line. The frontend finds a recipe by
name (`applyLaunchIntent`), adds the files, and starts them when `auto_start` is set. A
result is named `<stem>_upscaled_<N>x[_n].<ext>` (`output_ending`) and written to the
output folder the user set; the default is the Desktop. What was missing for a round trip:
a way for a caller that cannot pass arguments to start LocalSR, a place for the results the
caller can predict, and a way to learn when the work is done and where the results are.

## Decisions

1. **LocalSR stays the only place that does the work.** The plugins never run a model. They
   hand files to the app and read what it reports. Reason: recipes, fixes, model downloads,
   the GPU choice and the queue already live in the app; a second implementation in a plugin
   would drift.

2. **One file carries a launch: the run file (`*.localsr-run`).** JSON, version 1, the same
   fields as the command line (files, preset, recipe, auto_start) plus the two new ones
   below. LocalSR registers the extension (`tauri.conf.json` file association: the NSIS
   installer on Windows, `CFBundleDocumentTypes` on macOS), and `launch.rs` reads such a file
   wherever it finds one in the arguments, and `RunEvent::Opened` on macOS does the same.
   Reason: UXP cannot start a program with arguments. `shell.openPath` opens a file in the
   system's default application, with a user consent prompt and a manifest permission
   (`launchProcess.extensions`), and "can't pass command-line arguments"
   (<https://developer.adobe.com/uxp/guides/how-to/recipes/external-process/>,
   <https://developer.adobe.com/photoshop/uxp/2022/guides/uxp-guide/uxp-misc/manifest-v5/>).
   A file with a registered extension is the one supported route that carries a whole
   request. Lightroom uses the same file, so there is one format and one code path in the
   host, and no path of the user's goes through a shell command line (only the run file's,
   which the plugin makes itself).

3. **Two new launch fields, both optional and on the command line too.**
   - `--output-dir <folder>` / `output_dir`, and per file `{"path", "output_dir"}` in a run
     file: where the results of those files go. Reason: Lightroom can only stack a result with
     its original when both are in the same folder, so the result has to land beside the
     original; Photoshop wants results in its session folder, not on the Desktop. The folder is
     used by the next start that includes that file and is then forgotten
     (`run_report.rs`, `RunOutputs`), so a later run by hand goes where the user set. The
     folder is granted like a launch file is (`grant_output_folder`).
   - `--result-file <path>` / `result_file`: a JSON file the host keeps up to date while those
     files are processed. Written at once (the request arrived), again on every change, last
     when every file has ended. Reason: "done" and "where is the result" must be answered by
     the host, because the name of a result depends on the model, the counter and the format.
     The plugin polls the file; nothing is pushed. Only a name ending in
     `.localsr-result.json` is accepted, because the host overwrites the file: a run file
     from the internet must not be able to name `~/.zshrc`.

4. **Lightroom sends a TIFF with the user's edits by default.** A menu command renders the
   selected photos with `LrExportSession` (16-bit TIFF, sRGB) into a temporary folder;
   "original files" is the other choice. Reason: Lightroom edits are not in the original
   file, and Topaz itself recommends unedited RAW only for its RAW route. The result is
   imported with `catalog:addPhoto(path, photo, 'above')`, which stacks it with the original.

5. **Photoshop exports the active document as a flat TIFF copy**, asks LocalSR, and opens the
   result as a new document, or places it as a smart-object layer scaled to the canvas
   (a 4x result is four times the canvas, so it is scaled down; the document stays
   unchanged unless the user asks for the layer).

6. **Recipes: the plugin reads LocalSR's `settings.json` (names only) and offers them in the
   picker.** If the file is not readable (a portable copy, another profile) the two presets
   and "as LocalSR is set" still work, and Photoshop has a text field for a recipe name. The
   name is passed through `--recipe`, which the app already resolves exactly as it does for the
   Explorer picker.

7. **No export-filter plugin, no external-editor entry in this version.**
   - *Edit In > Additional External Editor* (Lightroom hands the editor a TIFF and imports it
     when the editor launches) needs the editor to write back into that file. LocalSR writes a
     new file, so Lightroom would import the untouched copy. It stays a documented fallback for
     "just open this photo in LocalSR": no automatic return.
   - An export-service or post-process filter would let "Export" run LocalSR, but it hides
     the progress and the result handling inside Lightroom's export dialog. The menu command
     is the same work with a progress bar and no dialog to configure. A filter can be added
     later on top of `Session.lua`.

8. **Rejected: a `localsr://` URL scheme.** `openExternal` could start it, but it needs a deep-link
   plugin, registration in three installers (the Store build registers nothing today), and,
   worse, any web page could then start LocalSR with a path in the URL. A run file needs the
   caller to write a file first.

9. **Rejected: a hot folder / the headless `localsr process`.** A hot folder would have UXP
   write into a watched folder and poll the output, but there is no watch folder in the
   desktop app, the name of the output is the app's to decide, and `--recipe` does not exist
   in the Python command line: recipes are stored in the host's `settings.json` and applied by
   the app's frontend (`applyRecipe`), so a headless route would need a second recipe
   resolver. The window-based hand-off applies a recipe exactly as the app does. The price is
   that LocalSR's window opens; the Finder and Explorer actions behave the same way.

10. **Plugin licence: MIT, in its own folder.** See "Adobe terms" below.

## The files

### Run file

```json
{
  "version": 1,
  "files": [
    "/Users/me/Pictures/2026/IMG_0001.tif",
    { "path": "/tmp/LocalSR-1/IMG_0002.tif", "output_dir": "/Users/me/Pictures/2026" }
  ],
  "preset": "best",
  "auto_start": true,
  "result_file": "/tmp/LocalSR-1/progress.localsr-result.json",
  "output_dir": "/Users/me/Pictures/LocalSR Results"
}
```

`preset` is `quick` or `best`; `recipe` (a saved recipe's name, up to 60 characters) can stand
in its place. Relative paths are relative to the run file. A file that is too large (4 MiB),
not JSON, or of another `version` adds nothing: LocalSR only comes to the front. The same
example is read by the host's tests and written by the Lua tests
(`integrations/contract/example.localsr-run`).

### Result file

```json
{
  "version": 1,
  "state": "finished",
  "items": [
    { "source": "/Users/me/Pictures/2026/IMG_0001.tif", "status": "completed", "progress": 100.0,
      "output": "/Users/me/Pictures/LocalSR Results/IMG_0001_upscaled_4x.png", "error": "", "partial": false }
  ]
}
```

`state`: `waiting` (no file has a job yet), `running`, `finished` (every file has ended).
`status` per file: `waiting`, `queued`, `running`, `completed`, `failed`, `cancelled`,
`interrupted`. `source` is the path as the caller wrote it. `output` is set only for a completed
job; `partial` marks a stopped job that kept only what it had finished. The host finds a
file's job by the file's canonical path and ignores jobs queued before the launch
(`Database::newest_jobs_since`). A directory in the file list is not tracked.

The file is replaced whole (a sibling file, renamed over it), and a caller that finds no file
within three minutes treats LocalSR as not having taken the request. After the file exists
there is no deadline; the user stops waiting, and LocalSR keeps working. A launch whose files
never start (an error dialog in LocalSR, a busy file) leaves the state at `waiting`; the host
stops keeping the file after 12 hours.

## Security

- A run file is as trusted as a command line: it can ask LocalSR to read files that LocalSR
  can already open as media (the launch files are granted the way Finder's are) and to write
  results into a folder. It cannot make LocalSR run a program, and no URL scheme is added.
- A result file must end in `.localsr-result.json`, and an output folder is only used by a start
  that includes the file it was given for. These limits exist because a `.localsr-run` file
  can arrive by download; opening one starts LocalSR on whatever it names, like double-clicking
  a photo does.
- The Photoshop plugin asks for `localFileSystem: fullAccess` (to read LocalSR's settings and
  the results, which live outside UXP's sandbox) and `launchProcess` for the one extension
  `.localsr-run`; Photoshop asks the user each time (or remembers the answer).

## Adobe terms

Checked 2026-11-30. Not legal advice; the owner should read the licence inside the Lightroom
Classic SDK download, which could not be fetched (it comes with an Adobe sign-in).

- **Developer Terms of Use, 18 June 2024**
  (<https://wwwimages2.adobe.com/content/dam/cc/en/legal/servicetou/Developer-Terms-en_US-20240618.pdf>)
  cover the Developer Tools and Developer Software. 4.1: a limited licence to use the
  Developer Tools "for the development and testing of your Developer Software" and to
  distribute them with it in object code. 5.1/5.2: Adobe may restrict distribution of
  software it has not approved, and "may require you to distribute approved Developer
  Software only through Adobe Exchange" or other approved channels. 7.2: a developer
  "may designate your Developer Software as free software", and Adobe may then distribute it
  without payment to the developer. 19.1: fees and revenue share apply to sales; the text
  mentions no fee for a free listing. 6.15: the developer must include their own end-user
  licence agreement (a licence file is in the plugin folder).
- **6.6 (viral open source):** the Developer Tools may not be combined with other software in a
  way that would require them to be "disclosed or distributed in source code form" or
  "redistributed at no charge", "which typically occurs in … GPL, AGPL, LGPL". The plugins
  contain none of Adobe's tools (the Lightroom and UXP APIs are provided by the host
  applications), and they are MIT-licensed in their own folder with their own `LICENSE`, so
  this is not triggered. **If 0.7.0 moves to AGPL, keep `integrations/` under MIT and do
  not ship Adobe SDK files in the repository.** The Lightroom SDK zip (headers, samples) must
  not be committed.
- **6.16 (machine learning):** Adobe Services or Software, "or any content, data, output … derived
  from" them, may not be used to "create, train, test, or otherwise improve any machine learning
  algorithms". The plugins send the user's own photos to the user's own copy of LocalSR to be
  enhanced; nothing is collected, trained or tested. Keep it that way: no telemetry, no
  using exported photos for model work.
- **Photoshop UXP, side-loading:** a `.ccx` is a zip of the plugin; double-clicking it installs it
  through Creative Cloud, with a warning that Adobe has not verified it; distribution "with
  `.ccx` files (outside the Marketplace)" to people you share it with is one of the two options
  Adobe lists (<https://developer.adobe.com/photoshop/uxp/2022/guides/distribution/distribution-options/>,
  <https://developer.adobe.com/photoshop/uxp/2022/guides/distribution/packaging-your-plugin/>).
  Packaging uses the UXP Developer Tool, which comes with the free Creative Cloud desktop
  app; a real plugin ID from the Developer Distribution portal is needed only for the
  Marketplace (the manifest ships a placeholder ID).
- **Adobe Exchange / Developer Distribution (Marketplace):** a publisher profile is needed, every
  plugin is reviewed, the free/paid choice is in the Services tab, and the FAQ names a 90% share
  for paid products only; neither the submission page nor the FAQ mentions a developer or listing
  fee (<https://developer.adobe.com/developer-distribution/creative-cloud/docs/guides/submission/overview>,
  <https://developer.adobe.com/developer-distribution/creative-cloud/docs/guides/faq>). Neither
  page mentions Lightroom Classic; Adobe's 2022 post says Lightroom Classic plugins can be
  uploaded to Exchange as ZIP or ZXP, and that executables and installers are allowed
  (<https://blog.developer.adobe.com/lightroom-classic-plugin-support-for-the-adobe-exchange-for-creative-cloud-14e4a0f690df>).
  The post does not say whether free listings cost anything. **Unverified: a listing fee, and
  whether a Lightroom Classic plugin can be listed free.** A Lightroom plugin installs fine
  as a plain `.lrplugin` folder from the Plug-in Manager; no account is needed for that.
- **Lightroom Classic SDK:** downloaded from the Adobe Developer Console after signing in
  ("Lightroom Classic", then View downloads). Not downloaded here; the plugin was written
  against the SDK documentation. The SDK itself is not needed to run or to test the plugin.

## What was and was not verified

Verified here, without the Adobe apps:

- Host: `parse_arguments` for the new flags and for run files (bad, huge, wrong version,
  nested, relative paths, per-file folders), the macOS open-document path, the report
  composition and file replacement, the queue query, and the per-file output folder in the start
  command (`cargo test`). The example run and result files are shared with the plugin tests.
- Lua (LuaJIT, 57 tests): the JSON reader and writer, argument and path quoting for macOS and
  Windows, the run file, the launch commands, the result file reader and the wait loop, result
  matching, and the whole sequence against a stubbed Lightroom and a stubbed LocalSR.
- JavaScript (Node's test runner, 42 tests): the same for UXP, a check of `manifest.json` against
  our reading of the manifest v5 rules, and the Photoshop calls against a stubbed Photoshop.

Only the Adobe apps (and a real LocalSR build) can show:

- That `LrExportSession:renditions()` and `waitForRender()` give the rendered path outside the
  export dialog, that `catalog:addPhoto(path, photo, 'above')` stacks (stacks need the same
  folder) and in which order, and that `io.open` and `LrTasks.execute` behave as assumed;
  the Windows quoting of `start "" "<file>"` through `LrTasks.execute`.
- That UXP accepts the manifest (icons, theme names, `fullAccess`), the `file:` URLs given to
  `getEntryWithUrl`, `saveAs.tiff`, the smart-object `placeEvent` descriptor and
  `layer.scale`, the consent dialog wording, and that Photoshop can read a file LocalSR just
  wrote.
- That the operating systems really open `.localsr-run` with LocalSR: macOS registers the type
  from the app bundle's `Info.plist`, which was not built here (the configuration passes
  Tauri's schema check); Windows registers it in the NSIS installer. The Microsoft Store
  package declares no file associations today (also not for images), so the plugins need an
  installed or portable-with-association copy on Windows until it does.

## Not in this version

No app UI (the "Install the Lightroom plugin" and "Install the Photoshop plugin" entries are
documentation only); no export-filter plugin; no video; no cancel-in-LocalSR from the plugin
(stopping the wait leaves the job running); no Lightroom CC (cloud) or Lightroom mobile.
