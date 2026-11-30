# LocalSR for Photoshop

A UXP panel (manifest v5, Photoshop 23.3 or newer). It exports the active document as a flat
TIFF copy, writes a LocalSR request file and opens it with the system (the only way UXP can start
a program with arguments), waits for LocalSR's progress file, and opens the result as a new
document or places it as a smart-object layer fitted to the canvas.

## Install

See [docs/adobe-plugins.md](../../docs/adobe-plugins.md). To load it from this folder: UXP
Developer Tool > Add Plugin > `manifest.json` > Load. To package: Actions > Package, which
makes a `.ccx` that installs by double-click.

The manifest's `id` is a placeholder. A real ID from the Adobe Developer Distribution portal
is needed only to list the plugin in the Marketplace.

## How it is built

| File | Role |
| --- | --- |
| `manifest.json`, `index.html`, `style.css`, `index.js`, `icons/` | the panel |
| `lib/session.js` | the round trip, with every outside service passed in |
| `lib/ps_adapter.js` | the only code that calls Photoshop and UXP |
| `lib/runfile.js`, `lib/report.js`, `lib/launch.js`, `lib/recipes.js`, `lib/placement.js`, `lib/paths.js` | request file, progress file, opening LocalSR, recipe names, layer fit, paths |

Permissions: `localFileSystem: fullAccess` (LocalSR's settings, its plugin token and the
results are outside UXP's sandbox) and `launchProcess.extensions: [".localsr-run"]`.

## Tests

```sh
cd integrations/photoshop && node --test tests/*.test.js
```

51 tests: paths for both systems, the request file and LocalSR's plugin token, the progress
file and the wait loop (with a fake clock), the recipe list, the whole round trip against a fake Photoshop and
LocalSR, the Photoshop calls against stubs, and a check of `manifest.json` against the
manifest v5 rules as we read them (`tests/manifest_check.js`; not Adobe's validator).

## Only Photoshop can show

Manual test (LocalSR 0.7.0 installed and started once; any document with a few layers):

1. UXP Developer Tool: Add Plugin, Load. Expect no manifest error (icons, theme names,
   `fullAccess` and `launchProcess` are the usual suspects). Window > Plug-ins > LocalSR opens
   the panel; the Settings list shows the two presets and your saved recipes.
2. Press Enhance this document with the Quick preset and "A new document". Expect a consent
   dialog naming LocalSR; allow it. Expect LocalSR to open and start by itself, the bar to
   follow it, and a new document with the result. The original document must be unchanged
   (no unsaved-changes dot).
3. Same with "A layer in this document": expect a smart-object layer scaled to fit the canvas.
4. Type a recipe name in the field: expect LocalSR to apply that recipe; a name that does not
   exist makes LocalSR show "Recipe not found" and the panel keeps waiting (Stop waiting ends it).
5. Deny the consent dialog: expect the message about permission, not a hang.
6. Quit LocalSR's registration (move the app, or use a portable copy) and try again: expect the
   "no application for LocalSR request files" message.
7. Windows: step 2; Photoshop must read a result file that LocalSR replaces every second
   without errors.

Assumptions to confirm in steps 2 and 3: `document.saveAs.tiff(entry, options, true)` writes a flat
copy under `executeAsModal`; `getEntryWithUrl('file:/…')` takes our URLs on both systems;
`openPath` accepts a `.localsr-run` path (not a `file:` URL); the `placeEvent` descriptor
and `layer.scale` do what `lib/placement.js` expects.
