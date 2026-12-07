# Lightroom Classic and Photoshop plugins

Two free plugins send photos from Adobe's apps to LocalSR and bring the results back. LocalSR
does the work on your computer; the plugins only hand it the files and read what it reports.
They need LocalSR 0.7.0 or newer, installed and started once: that registers its request files
with the system and makes the plugin token, a secret in LocalSR's settings folder that the
plugins copy into each request so that LocalSR knows the request comes from them.

| | Lightroom Classic | Photoshop |
| --- | --- | --- |
| What you send | the selected photos | the active document |
| Where you start | File or Library > Plug-in Extras > Edit in LocalSR… | Window > Plug-ins > LocalSR |
| What comes back | each result in the folder of its original, imported and stacked with it | a new document, or a layer in the document |
| Needs | Lightroom Classic (plugin SDK 6.0 or newer; Windows, macOS) | Photoshop 24.4 (UXP 7) or newer (Windows, macOS) |

Not supported: Lightroom (cloud) and Lightroom mobile, Linux, video, Photoshop Elements.

## Install the Lightroom plugin

1. Copy the folder `integrations/lightroom/LocalSR.lrplugin` from the LocalSR source (or the
   plugin zip) to a place that stays, for example `Documents/Lightroom Plugins`.
2. In Lightroom Classic: File > Plug-in Manager > Add, choose the `LocalSR.lrplugin` folder.
   It shows as enabled.
3. Optional, in the same dialog under LocalSR: the location of LocalSR (leave it empty unless
   the plugin cannot find it) and a results folder.

Select photos, then File > Plug-in Extras > Edit in LocalSR… (or Library > Plug-in Extras).
Choose the settings (as LocalSR is set, the Quick or the Best preset, or one of your saved
recipes), whether to send your photos with their Lightroom edits (16-bit TIFF copies) or the
original files, and where results go. Lightroom shows a progress bar while LocalSR works;
each result is imported as it is ready. Stopping the wait does not stop LocalSR.

Results are saved in the folder of the original so that Lightroom can stack them (a stack
holds photos of one folder). A result format Lightroom cannot import (WebP, AVIF) is
reported; use PNG, JPEG or TIFF as the output format in LocalSR.

## Install the Photoshop plugin

Either:

- **Side-load the package.** Double-click `LocalSR.ccx` (built from `integrations/photoshop` with
  the UXP Developer Tool, Actions > Package) and confirm in Creative Cloud; Adobe warns that it
  has not verified the plugin. Or
- **Load it from the folder** for testing: open the UXP Developer Tool (Creative Cloud desktop
  app > Apps > search "UXP Developer Tool"), Add Plugin, choose `integrations/photoshop/manifest.json`,
  Load.

Then Window > Plug-ins > LocalSR. Open a document, pick the settings, choose a new document
or a layer, and press Enhance this document. The first time, Photoshop asks whether LocalSR
may be opened; allow it (the answer can be remembered). LocalSR opens, works, and the result
appears in Photoshop. A layer is placed as a smart object scaled to fit the canvas.

## If it does not work

- **"The system has no application for LocalSR request files" / nothing opens.** Start LocalSR
  once from the Applications folder (macOS) or after installing it with its installer (Windows).
  A portable copy and the Microsoft Store version do not register the request file type; in
  Lightroom set the location of LocalSR in the Plug-in Manager; Photoshop needs the installed
  copy.
- **"LocalSR's plugin token was not found."** The plugins read it from LocalSR's settings
  folder (`LocalSR/next/plugin-token`), which an installed LocalSR makes the first time it
  starts. Start LocalSR once and try again. A portable copy makes none; it works with the
  plugins only when an installed LocalSR on the same account has been started once.
- **LocalSR says a request file without the plugin token was opened.** It got a
  `.localsr-run` file that no plugin of yours wrote (for example one that was downloaded), or one
  written before the token existed. Only its files were added; nothing starts by itself and no
  folder from it is used.
- **"LocalSR did not answer."** LocalSR did not accept the request within three minutes. Start
  it yourself and try again.
- **A recipe is missing from the list.** The list is read from LocalSR's settings file
  (`LocalSR/next/settings.json`). A portable copy keeps its settings elsewhere; Photoshop has a
  text field for the recipe's name, and the presets always work.
- **The plugin waits but nothing runs.** LocalSR may show a dialog (a model to download, a
  recipe that no longer exists, a busy file). Answer it in LocalSR; the plugin keeps waiting.

## What the plugins send and keep

Photos go from the Adobe app to LocalSR on your computer, in a temporary folder that the
plugin deletes when the run is finished. Nothing is sent over the network; neither plugin
collects data. They write one small request file and read one progress file in that folder;
the request file, which carries the plugin token, is deleted as soon as LocalSR has answered.
If LocalSR has not confirmed that it got the request when the plugin stops waiting, the request
stays in the plugin's private temporary folder (LocalSR may still read it), and the next run of
the plugin removes it once it is ten minutes old. The photo copies of such a run stay for the
same reason; the next run removes them once they are a day old. A result LocalSR writes after
that stays where LocalSR shows it.

## For developers

How it works, and why: [design](design/adobe-plugins.md). The launch options a caller can use
(they work from a command line too):

```text
LocalSR <files…> [--preset quick|best | --recipe "<name>"] [--auto-start]
        [--output-dir <folder>] [--result-file <name>.localsr-result.json]
LocalSR request.localsr-run
```

A `.localsr-run` file is JSON with the same fields and the plugin token; without the token it
only adds its files. See the design document for the format of it and of the progress file the
host writes, and for what the host refuses (output folders, result file locations). An output
folder is used only together with `--auto-start`. Tests: `integrations/check.sh` (needs `luajit` and
`node`; `brew install luajit node`). Neither Lightroom nor Photoshop is needed for them; what
they cannot show is listed in the design document and in each plugin's README.
