# Translating LocalSR

Thank you for helping bring LocalSR to more languages. You do not need to be a developer to translate it: every translatable string lives in a plain JSON file.

Partial translations are welcome. Any key you leave out (or leave empty) automatically falls back to English in the app, so you can translate one section at a time and open a pull request whenever you are ready.

## Easiest way (no git or code editor needed)

1. Open [`translate/LocalSR-translate.html`](translate/LocalSR-translate.html) on GitHub and click **Download raw file** to save it to your computer.
2. Double-click the downloaded `LocalSR-translate.html` file to open it in your browser (Chrome, Edge, Firefox, or Safari). It runs completely offline.
3. Pick your language at the top (for example Simplified Chinese `zh-CN`, German `de`, Japanese `ja`, or choose **Other language** and enter a BCP 47 tag). Start with the **Start here** group, which covers the main window, Settings, first launch, and errors.
4. Your work autosaves in the browser. You can also click **Import a file** to continue from an existing JSON catalog.
5. Click **Download `<lang>.json`** when you are ready (a partial translation is fine).
6. Send the downloaded file in either of two ways:
   - **Easiest:** drag your `<lang>.json` into a comment on a LocalSR issue on GitHub (for example the translation issue for your language) and add the line "I agree to the LocalSR contributor licence agreement" ([`docs/legal/CLA.md`](docs/legal/CLA.md); you keep your copyright). A maintainer adds it to the app and credits you.
   - **Pull request:** open [`desktop/src/locales/`](desktop/src/locales/), click **Add file** > **Upload files**, drop your `<lang>.json`, and open a pull request. Your first pull request asks you to agree to the same agreement.

## Where the translation files live

All desktop app catalogs are in [`desktop/src/locales/`](desktop/src/locales/):

| File | Purpose |
|---|---|
| `en.json` | English source text (do not edit unless changing the English UI) |
| `en.context.json` | Plain-English description of where each key appears and what its placeholders mean |
| `zh-CN.json` | Simplified Chinese (简体中文) |
| `de.json` | German (Deutsch): standard German spelling with ß; impersonal UI text, and lowercase „du“ where the user is addressed |
| `ja.json` | Japanese (日本語) |
| `pseudo.json` | Auto-generated test file for developers (do not edit by hand) |

Each catalog uses the **i18next JSON v4** format, so it can be edited directly in a text editor or imported into Weblate or Crowdin without conversion.

## Translating an existing language

1. Open `desktop/src/locales/en.json` alongside `desktop/src/locales/en.context.json`.
2. Open your language's file (for example `desktop/src/locales/zh-CN.json` or `desktop/src/locales/de.json`).
3. Copy the keys you want to translate into your language file and replace the English values on the right side of the colon. Keep the key names on the left unchanged.
4. Keep keys in alphabetical order (A-Z) and end the file with a newline.

Example (`desktop/src/locales/de.json`):

```json
{
  "settings.footer.done": "Fertig",
  "settings.section.general": "Allgemein",
  "settings.title": "Einstellungen"
}
```

## Starting a new language

1. Create a new file in `desktop/src/locales/` named after the language's standard BCP 47 tag (for example `fr.json` for French, `ko.json` for Korean, `pt-BR.json` for Brazilian Portuguese, or `zh-TW.json` for Traditional Chinese).
2. Start with `{}` and add translated keys from `en.json`.
3. To make the new language selectable in **Settings > General > Language**, register it in three small places (or mention it in your pull request and a maintainer will add it for you):
   - `desktop/src/lib/i18n/catalogs.ts` (`SHIPPED_LOCALES` and `CATALOGS`)
   - `desktop/src/lib/i18n/detect.ts` (first-launch OS language matching)
   - `desktop/src/lib/types.ts` and `desktop/src-tauri/src/{types,commands}.rs` (saved setting validation)

## Placeholders

Words inside double curly braces like `{{name}}` or `{{size}}` are filled in by the app at runtime.

- **Keep placeholder names exact**: never translate the word inside `{{...}}`, and keep every placeholder that appears in `en.json`.
- **Move them naturally**: you can place `{{...}}` wherever your language's grammar puts it.
- Check `en.context.json` if you are unsure what a placeholder contains.

Example:

```json
// en.json
"settings.storage.dataFolder.freeSpace": "{{size}} free on this drive"

// de.json
"settings.storage.dataFolder.freeSpace": "{{size}} auf diesem Laufwerk frei"

// zh-CN.json
"settings.storage.dataFolder.freeSpace": "此驱动器剩余 {{size}}"
```

## Plurals

Plural keys end with a suffix matching your language's standard CLDR plural categories (`_zero`, `_one`, `_two`, `_few`, `_many`, `_other`).

- **English and German** use `_one` and `_other`.
- **Simplified Chinese, Japanese and Korean** only use `_other`.
- **Polish, Russian, Arabic and other languages** use their full set of CLDR categories (the app selects the right suffix automatically via `Intl.PluralRules`).

If you translate a plural key in your language, include all categories that your language requires:

```json
// en.json (requires _one and _other)
"statusBar.action.cancelDownload_one": "Cancel download",
"statusBar.action.cancelDownload_other": "Cancel downloads"

// de.json (requires _one and _other)
"statusBar.action.cancelDownload_one": "Download abbrechen",
"statusBar.action.cancelDownload_other": "Downloads abbrechen"

// zh-CN.json (requires only _other)
"statusBar.action.cancelDownload_other": "取消下载"
```

## What not to translate

Leave these names and technical terms in their original form:

- **App name**: `LocalSR`
- **Model and architecture names**: `SeedVR2`, `FlashVSR`, `Real-ESRGAN`, `Kandinsky ImageSR`, `HAT`, `SPAN`, `PULSE`, `NAFNet`, `FBCNN`, `SCUNet`, `RealPLKSR`, `SwinIR`, `RIFE`, `BiRefNet`, `DDColor`, `CIDNet`, `MI-GAN`, `Qwen`, `FLUX.2`, `Mage-Flow-Edit-Turbo`, `Reflections`, `AstroDeconv`
- **File formats and codecs**: `PNG`, `JPEG`, `JPG`, `TIFF`, `WebP`, `HEIC`, `DNG`, `FITS`, `RAW`, `MP4`, `MKV`, `MOV`, `WMV`, `DivX`, `FLV`, `AV1`, `VP9`, `FFV1`, `H.264`, `HEVC`, `ProRes`, `HDR`, `SDR`, `HLG`, `PQ`
- **Units and measurements**: `B`, `KB`, `MB`, `GB`, `TB`, `MP`, `px`, `fps`, `dB`, `PPI`, `CV`, `%`, `2×`, `3×`, `4×`
- **Hardware, runtimes and system names**: `CPU`, `GPU`, `NPU`, `RAM`, `VRAM`, `CUDA`, `ROCm`, `DirectML`, `OpenVINO`, `QNN`, `Metal`, `Core ML`, `Neural Engine`, `MLX`, `ONNX`, `WebGL`, `FFmpeg`, `Finder`, `Explorer`, `macOS`, `Windows`, `Linux`, `Snapdragon`, `GitHub`

## Testing your translation in the app

If you have Node.js installed and want to preview your changes live:

1. From `desktop/`, run `npm run dev:web` (or `npm run tauri -- dev` for the full desktop app — see [`CONTRIBUTING.md`](CONTRIBUTING.md)).
2. Open **Settings** (`⌘,` on macOS or `Ctrl+,` on Windows/Linux).
3. In **General > Language**, pick your language. Translated labels update immediately without restarting.

### Checking your files and coverage

From `desktop/`, run:

```sh
npm run i18n:check
```

This checks that:

- JSON is valid, sorted alphabetically, and has no duplicate keys.
- Every key exists in `en.json`.
- Placeholder sets (`{{...}}`) match `en.json` exactly.
- Plural groups include every category required for your language.

To see how many keys are translated in a file:

```sh
node -e '
const fs = require("fs");
const en = Object.keys(JSON.parse(fs.readFileSync("desktop/src/locales/en.json", "utf8"))).length;
for (const file of ["zh-CN.json", "de.json", "ja.json"]) {
  const cur = JSON.parse(fs.readFileSync("desktop/src/locales/" + file, "utf8"));
  const done = Object.values(cur).filter(Boolean).length;
  console.log(file, `${done}/${en} (${Math.round((done / en) * 100)}%)`);
}
'
```

### Checking layout overflow (developers)

To verify that longer translations do not clip or break layout, open the app in dev mode and enable the pseudo-locale in the browser console:

```js
localStorage.setItem('localsr.i18n.pseudo', '1');
location.reload();
```

Then select **Pseudo [Þšëüðö]** in **Settings > General > Language**. Every extracted string appears in `[brackets]` with accented letters and about 35% extra length; any plain English text without brackets is an unextracted literal.

## Submitting your translation

Open a pull request on [GitHub](https://github.com/HerRei/local-upscale) with your updated file under `desktop/src/locales/`. Please include which language you translated and note any terms you would like reviewed. See [`CONTRIBUTING.md`](CONTRIBUTING.md) for the contributor licence agreement.
