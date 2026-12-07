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
   which the plugin makes itself). Because any file with that extension opens LocalSR,
   including one from a download, a run file only does more than add its files when it
   carries the plugin token (see [Security](#security)).

3. **Two new launch fields, both optional and on the command line too.**
   - `--output-dir <folder>` / `output_dir`, and per file `{"path", "output_dir"}` in a run
     file: where the results of those files go. Reason: Lightroom can only stack a result with
     its original when both are in the same folder, so the result has to land beside the
     original; Photoshop wants results in its session folder, not on the Desktop. The folder is
     used only by the launch's own automatic start (`auto_start`), which names the launch
     (`launch_id`, `StartBatchInput::launch_ids`); any other start of those files, and
     removing them from the list, forgets it (`run_report.rs`, `RunOutputs`), so a run by hand
     goes where the user set. A launch without `auto_start` gets no folder. The folder is made
     when that start begins, not when the request arrives, and must then still resolve to the
     place that was checked; it is not added to the session's output grants, so nothing else
     may write there. A start prepares, and checks for free space, only the folders its jobs
     write to: a start whose every photo has a launch folder does not touch the saved output
     folder. A refused folder refuses the whole request: nothing is added or started, and the
     window says which folder and why (no fall-back to the saved output folder). Refused:
     a network or device path, `/` or a drive, the home folder or a folder above it, a hidden
     folder (a name starting with `.`, or `$` on Windows) except inside the temporary folder,
     and a system folder (`/etc`, `/usr`, `/System`, `/Library`, `/private`, `/var`, another
     account's home; on Windows `Windows`, `Program Files`, `ProgramData`, `Users` other than
     one's own, …) unless it lies in the home or temporary folder; checked by the text and
     again with links resolved (`launch::usable_output_folder`, `run_report::vetted_output_folder`).
   - `--result-file <path>` / `result_file`: a JSON file the host keeps up to date while those
     files are processed. Written at once (the request arrived), again on every change, last
     when every file has ended. Reason: "done" and "where is the result" must be answered by
     the host, because the name of a result depends on the model, the counter and the format.
     The plugin polls the file; nothing is pushed. Only a name ending in
     `.localsr-result.json` is accepted, because the host overwrites the file, and only in the
     run file's own folder (for a command line, the working folder) or in the temporary
     folder: both plugins write the run file and the result file into one temporary folder.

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
  "plugin_token": "<the 64 hex digits of LocalSR/next/plugin-token>",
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
not JSON, of another `version`, with more than 1000 files or (with the token) more than 100
different output folders adds nothing: LocalSR only comes to the front. A folder in `files`
and a network or device path anywhere in the file are dropped. Without `plugin_token`, or with
a wrong one, only `files` is read (see [Security](#security)). The same example is read by the
host's tests and written by the Lua tests (`integrations/contract/example.localsr-run`).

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

The file is first published exclusively inside a verified non-symlink parent directory handle
(refusing to overwrite any pre-existing file at the target path or follow a temp-dir symlink),
and subsequent updates verify the live file still matches the launch's owned `FileIdentity`
before replacing it atomically. When the request carries a `session_id`, every report echoes it
so Adobe plugins ignore substituted reports. A result file name that is a link, a folder or anything but a plain file is refused. A caller
that finds no file within three minutes treats LocalSR as not having taken the request. After the file exists
there is no deadline; the user stops waiting, and LocalSR keeps working. A launch whose files
never start (an error dialog in LocalSR, a busy file) leaves the state at `waiting`; the host
stops keeping the file after 12 hours.

## Security

**Threat model.** A `.localsr-run` file opens LocalSR wherever it comes from: the extension is
registered (`tauri.conf.json`), and a browser download, a mail attachment or a file in a shared
folder can be opened with a double-click. Such a file is written by someone else. Before the
token, it could make LocalSR read photos it named (relative paths reach `../Pictures` from
Downloads), start work on them with any recipe, save the results into any folder (a synced
folder such as `../Dropbox/Shared`, a system folder, a network share), and write a result file
that listed which of up to 10,000 paths exist. The plugins, by contrast, run as the user inside
Lightroom or Photoshop.

**The plugin token.** An installed LocalSR makes a random 256-bit secret the first time it
starts, in its profile folder beside `settings.json` (`LocalSR/next/plugin-token`; on macOS and
Linux readable only by the user, on Windows inside the user's own Local AppData). It is written
to a file of its own (created new, 0600) and then linked to the token's name, which fails when
another start published one meanwhile; that one is kept. On macOS and Linux a token file that
someone else owns, that others may read or write, or that is a link is not used and is made
anew; this is checked on the opened file. The plugins read it, as they read the recipe names
(on Windows from the Local AppData folder the environment names, where the runtime tells it),
and copy it into each run file as `plugin_token`. The host compares it in constant time
(`subtle`, `plugin_token.rs`) and reads the file again for every launch. A portable copy never
makes a token (its data folder can be prepared by someone else, and the plugins do not look
there); it accepts the account's token when an installed LocalSR made one.

The plugins do not place `plugin_token` in the `.localsr-run` file handed to the OS file
association (so another application registered as the default handler never receives the
credential). Instead, each plugin writes the full authenticated request — including
`plugin_token` and a random per-session `session_id` — into private profile storage
(`LocalSR/next/plugin-requests/<32-hex>.json`, `0700`/`0600` on macOS and Linux) and passes
only a one-use reference stub (`{"version": 1, "request_ref": "<32-hex>"}`) in a CSPRNG,
exclusively created session folder (`mkdir -m 700` on macOS, `cmd /V:OFF /C mkdir` on Windows).
The host reads and immediately unlinks the private request on first consumption through a
verified directory handle; the plugins also remove both files on launch failure, acknowledgement,
or stale cleanup (>10 minutes). An unsigned `.localsr-run` performs zero target filesystem I/O,
grants nothing, and asks the user for explicit approval before adding any local photo paths.
Both plugins verify `session_id`, match `source` against exported inputs, enforce direct-child
regular non-symlink outputs inside the approved destination folder, and cap report size (4 MiB),
items (1000), and JSON nesting depth (32).

**One request per file.** Each run file is a request of its own: it is never merged with the
other files of a command line or of a macOS open event, or with another run file. Its caps
apply to it alone. At intake the host freezes each signed request's canonical source paths and
`FileIdentity`, binds admitted `media_id`s directly to their approved source and destination in
`RunOutputs` (rejecting any source swap or lost explicit override instead of falling back to the
user's saved destination), creates launch output folders and job scratch directories through
non-symlink `VerifiedDirHandle` walks, and passes the verified directory identity to the worker
for output publication. Its progress file reports only the jobs its own start admitted (by job id,
`RunJobs`), never a later job for the same photo. The window handles each request on its own: one
that fails (a file that cannot be added, a recipe that is gone) does not drop or stop another.
Requests start one after the other, each with its own photos, settings, and captured `editPrompt`
restored and passed through Start so concurrent Edit recipes never cross prompts; a request waits
until the work before it has ended. The window starts a request's photos by the media ids the host
returns for them, never by comparing the paths it sent with the canonical paths the list keeps
(on Windows `\\?\C:\…`), and a request none of whose files could be added starts nothing (never
what is selected). An Edit start goes through the same launch-id check as any other.

- **With the token** a run file is a request from a program running as the user: it may set
  `auto_start`, a preset or recipe, output folders and a result file, within the limits below.
- **Without it** (missing, wrong, or of the wrong type) a run file only adds its files to the
  media list: photos (by their extension) that exist and are regular files, each granted as a
  single file. No
  recipe or preset, no output folder, no result file, no start. The version, the files and the
  token are read first and the other fields one by one after, so a field of the wrong type
  never hides that the request was unsigned. The window says: "This request file does not carry
  LocalSR's plugin token, so only its files were added. Nothing was started, and no output
  folder or progress file from it is used." When its files could not be added (the queue is
  busy, a file is not media), it says that instead, with the reason; the notice does not depend
  on selecting the added photo.

**Limits that hold even with the token** (they keep a mistake or a stolen token small):

- Every path of a request, signed or not, is checked by its text before any filesystem call
  (`launch::plain_path`), in `files`, `output_dir` and `result_file`, and the run file's own
  path: no network or device prefix (`\\server\share`, `\\?\UNC\…`, `\\.\…`,
  `//server/share`), no drive-relative path (`C:photo.tif`), no `:` after the drive (an
  alternate data stream), no name ending in a dot or a space, and no reserved Windows device
  name (`CON`, `PRN`, `AUX`, `NUL`, `COM0`–`COM9`, `LPT0`–`LPT9`, also with an extension such
  as `NUL.tif`). The check runs on every platform.
- A request names photos: an entry without a photo extension, or one that is not a regular file,
  is dropped. Its files are granted one by one (`grant_media_files`), never as a folder, and
  are added through their own path in the host (`add_request_media`), which checks again that
  each is a regular file and a photo and never lists a folder: one that becomes a folder after
  it was read adds and grants nothing inside it.
- A run file and the token file are opened only when the name is a plain file (checked first,
  without following a link), then without following a link and without waiting (`O_NOFOLLOW`,
  `O_NONBLOCK` on macOS and Linux; on Windows a reparse point on the opened file is refused),
  and the opened file must be a regular file: a FIFO or a device there cannot hold up LocalSR.
  A run file is read once from that open file, never past 4 MiB.
- Output folders: see decision 3. They are made only when the launch's own start begins, used by
  that start only, and granted to nothing else; `/`, a drive, the home folder, hidden folders
  (outside the temporary folder) and system folders are refused, and a refused one refuses the
  request.
- The result file: only in the run file's folder or the temporary folder, only with the
  `.localsr-result.json` name, never written through a link (see "Result file").
- At most 1000 files and 100 output folders per run file, checked for each file on its own
  before anything is queued.
- Reading a request (the run file, its files and folders) happens on a thread of its own, one
  request after another, never on the window's thread (`lib.rs`, `on_launch_thread`). The
  request a fresh start brings is read before the window exists.

**The token file.** It is made under an exclusive lock on `plugin-token.lock` beside it: inside
the lock a token file that is missing, damaged, a link or readable by others is removed, and
a new one is created (only if nothing is there), written and synced; nothing else removes it.
Readers check its length and form, so a half-written file is no token. When LocalSR cannot
make it, it says so at start (the plugins will report a missing token).

**The plugins and the request file.** Both write the request into a session folder of their own
in the user's temporary folder; Lightroom stops when it cannot make that folder private
(`chmod 700` on macOS). They check every path against the same text rules as the host before
writing (a reserved name such as `AUX.tif` is refused with its name; Photoshop names its export
`AUX_.tif`), and they remove the request once LocalSR has answered, when it was never
delivered, and when writing it failed, waiting for that removal and trying a failed one once
more. A request LocalSR has not confirmed (the user stopped waiting, or no answer came) stays
in the private folder, as LocalSR may still read it, and the plugin says that receipt was not
confirmed; the next run of the plugin removes such requests once they are ten minutes old.
The TIFF copies of such a run stay too, and the next run removes those directly in its own
session folders (Lightroom: `LocalSR-` and 32 hex digits) once they are a day old, then an
empty Lightroom session folder of the same age. Photoshop's `results/` folder is never swept:
after "Stopped waiting" LocalSR may still write the only copy of a result there.

**What remains.**

- Anything running as the user can read the token, as it can read the settings, the queue and
  the photos themselves, and can then write a trusted run file. The token keeps out files that
  arrive from elsewhere; it does not protect against local malware, which needs no LocalSR to
  do harm.
- Anything running as the same user can also change the files and folders a request uses; the
  token file's protection is its mode (0600) and the user's own profile folder. Inherited
  access-control entries are not checked: on Windows the file takes the profile folder's ACL,
  and on macOS an ACL inherited from the folder can add readers that the mode does not show.
- A trusted run file still applies its recipe or preset as the window's current choice, and a
  start of several files turns on batch mode; both are saved, as the same choice made by hand
  or through the Finder and Explorer actions is. Each request's own start runs with its own
  settings (above), but the last request's settings stay as the window's choice.
- All checks work on paths, not on open folders. Someone who can already write in the user's
  folders can swap a folder of the request (or one above it, or one above the progress file) for
  a link or a junction between the check and the use: when the start makes an output folder,
  while a queued job waits, or between two writes of the progress file. The folder is checked
  again, by its resolved path, when the start makes it, which narrows that window but does not
  close it; closing it needs handle-relative file access (`openat`-style) through the engine's
  output path as well. The same holds for a link that is already there when the request
  arrives: a link under the temporary folder can lead the first write of the progress file
  elsewhere (only a link at the progress file's own name is refused). On a case-sensitive
  Windows folder, two folders whose names differ only in case count as one when the progress
  file's folder is compared. All of this needs local write access to the user's folders, which
  is outside the threat model above (a file that arrives from elsewhere).
- A path that looks local can still lead off the computer: a drive letter mapped to a network
  share, or a local link to one. Only the text is checked before the first filesystem call.
- A signed request may choose an output folder that is hidden by attribute but not by name, such
  as `AppData` under the home folder on Windows: the plugin's user chose it, and only names
  starting with `.` or `$` and the listed system folders are refused.
- A retry on the CPU of a job whose result went to a launch's folder is refused with a message
  (the job is marked in its `ui_json`); the photo is started again instead. There are no older
  jobs without the mark: the plugins and launch folders are new in 0.7.0.
- The request a fresh start brings is read on the main thread, before the window exists, and is
  read twice there (once for the command-line flags, once with the token). When the launch
  thread cannot be started, a request is read on the thread that received it. The window's own
  `add_media` and `add_request_media` check their files on the command's thread, as for any
  opened file.
- When several file-manager launches (not request files) arrive within a moment, the window
  collects their files into one start, as it does for a multi-selection in Finder or Explorer.
- A relocated Local AppData folder is found only where the plugin runtime tells it
  (`LOCALAPPDATA`): Lightroom's SDK does not promise `getenv`, and UXP may offer no environment.
  Without it the plugins look under the home folder and report a missing token.

**Why the file association stays.** The association is what lets Photoshop's UXP open LocalSR
at all (it cannot pass arguments). With the token, a run file from a download is no more than
opening the photos it names, which any image file associated with LocalSR can already do;
`rank: Default` for `.localsr-run` gives it no more than that. No URL scheme is added, so a web
page cannot open LocalSR without the user opening a downloaded file first.

**Plugin permissions.** The Photoshop plugin asks for `localFileSystem: fullAccess` (to read
LocalSR's settings, its token and the results, which live outside UXP's sandbox) and
`launchProcess` for the one extension `.localsr-run`; Photoshop asks the user each time (or
remembers the answer).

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
  this is not triggered. **0.7.0 moves the desktop app to the AGPL; `integrations/` stays
  under MIT. Do not ship Adobe SDK files in the repository.** The Lightroom SDK zip (headers,
  samples) must not be committed.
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
  nested, relative paths, per-file folders, too many files or folders), the macOS open-document
  path, the report composition and file replacement, the queue query, and the per-file output
  folder in the start command (`cargo test`). The example run and result files are shared with the plugin tests.
- Lua (LuaJIT, 75 tests): the JSON reader and writer, argument and path quoting for macOS and
  Windows, the run file and the token, the launch commands, the result file reader and the wait
  loop, result matching, and the whole sequence against a stubbed Lightroom and a stubbed LocalSR.
- JavaScript (Node's test runner, 61 tests): the same for UXP, a check of `manifest.json` against
  our reading of the manifest v5 rules, and the Photoshop calls against a stubbed Photoshop.
- Security (`cargo test`): a run file without the token or with a wrong one only adds its files;
  network, device and folder entries are dropped; refused output folders (`/`, home, hidden,
  system, links to them); the result file location, links at the result and temporary names;
  the token file's creation, permissions and comparison; the output folder is made only by the
  launch's own start, not granted, and dropped by a start by hand or by removing the media
  (`launch.rs`, `run_report.rs`, `plugin_token.rs`, `commands/tests.rs`); and in the window, the
  notice and the launch ids of an automatic start (`App.test.ts`).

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
