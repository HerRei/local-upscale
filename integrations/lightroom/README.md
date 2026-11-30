# LocalSR for Lightroom Classic

`LocalSR.lrplugin` adds File > Plug-in Extras > Edit in LocalSR… (and the same under Library >
Plug-in Extras). It renders the selected photos (or takes the originals), asks the LocalSR
desktop app to enhance them, shows a progress bar, and imports each result next to its
original, stacked with it.

## Install

File > Plug-in Manager > Add > choose the `LocalSR.lrplugin` folder (keep it somewhere
permanent). Needs LocalSR 0.7.0 or newer, started once. More: [docs/adobe-plugins.md](../../docs/adobe-plugins.md).

## How it is built

| File | Role | Needs Lightroom |
| --- | --- | --- |
| `Info.lua` | plugin id, menu commands, plug-in info provider | reads it |
| `RunLocalSR.lua` | the menu command: dialog, renders, imports | yes |
| `PluginInfo.lua` | the Plug-in Manager section (LocalSR location, results folder) | yes |
| `Session.lua` | the whole round trip, with every outside service passed in | no |
| `RunFile.lua`, `Report.lua`, `Launch.lua`, `Recipes.lua`, `Results.lua` | the request file, the progress file, the start command, recipe names, result matching | no |
| `Json.lua`, `Paths.lua` | JSON reader/writer, path and shell quoting | no |

Lightroom runs Lua 5.1 and gives plugins no JSON library, hence `Json.lua`. The modules that do
not call `import` are tested under LuaJIT.

## Tests

```sh
cd integrations/lightroom/tests && luajit run.lua     # brew install luajit
```

75 tests: JSON, quoting for macOS and Windows, the request file and LocalSR's plugin token
(also against `integrations/contract`), the start commands, the progress file and the wait loop, result
matching, and `Session.run` against a stubbed Lightroom and LocalSR (stacking, per-folder
results, failures, no answer, stopping the wait, no token, nothing deleted that the plugin did
not make).
Every `.lua` file is also compiled.

## Only Lightroom can show

Manual test (needs LocalSR 0.7.0 installed and started once, and a catalog with a few photos
in two different folders, one of them a RAW):

1. Plug-in Manager > Add the folder. Expect LocalSR enabled, no error text; the LocalSR section
   shows two fields.
2. Select one JPEG, File > Plug-in Extras > Edit in LocalSR…. Expect the dialog with the
   recipe popup listing your saved recipes after the two presets. Choose Quick preset, "with
   Lightroom edits", "Beside the originals", stacking on. Enhance.
3. Expect a progress bar, LocalSR opening and starting by itself, then a new photo imported
   beside the original and stacked with it (check the stack order; the plugin asks for the new
   photo "above" the original), and a message "1 of 1 photos enhanced."
4. Repeat with three photos from two folders including the RAW, "original files": expect each
   result in its own original's folder, all stacked, and Lightroom's progress following
   LocalSR's.
5. Choose "In the results folder": expect the results in that folder, not stacked.
6. With LocalSR closed, run again: expect it to open, and the same result. With LocalSR running
   and busy, run again: expect the second run to join the queue.
7. Press Cancel in Lightroom's progress bar mid-way: expect "Stopped waiting"; LocalSR keeps working.
8. Windows only: step 2 again; `start "" "<file>"` through `LrTasks.execute` must open LocalSR
   without leaving a console window and without blocking Lightroom. If it blocks or fails, set
   the LocalSR location in the Plug-in Manager and retry, and report which command failed.
9. In LocalSR set the output format to WebP, run once: expect a message that Lightroom cannot
   import WebP, and no stray import.

Assumptions in the code to confirm in step 2 to 4: `LrExportSession:renditions()` +
`rendition:waitForRender()` return the rendered path outside the Export dialog;
`catalog:addPhoto(path, photo, 'above')` stacks; `io.open` works for writing the request file;
`LrTasks.pcall` exists. A failure of any shows as a message in the final dialog.
