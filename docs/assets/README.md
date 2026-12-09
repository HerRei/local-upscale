# Documentation images

## Before and after

`cliffs-split.webp` shows a 330 × 165 pixel detail of a photo of sea cliffs by Hermes Reisner
(iPhone 11 Pro, 3 March 2023), reduced with Lanczos to 1100 × 825 before the run. Left of the line is
the input detail, enlarged 4× with bicubic and nothing else. Right of the line is the 4× result of
LocalSR Photo S (`localsr_quick_x4_v1`) from LocalSR 0.7.2-beta on the CPU, with no sharpening,
denoising, colour change or resizing afterwards. The file is 1320 × 660 pixels, lossless WebP.

## Wordmark

`localsr-wordmark-light.svg` and `localsr-wordmark-dark.svg` hold the LocalSR mark and the name, set
in Host Grotesk at weight 600 and converted to outlines, on a transparent ground.

## Window

`localsr-window-light.webp` and `localsr-window-dark.webp` show the window of LocalSR 0.7.2-beta on a
Mac, in light and dark appearance. They are rendered from the app's own interface code (commit
`0ce5b01e`) in its test harness, not captured from a running copy. A stand-in for the engine reports
the same features as the real 0.7.2 Mac engine, and the Mac frame and shadow are drawn afterwards. The
photo is the same one as above, resized to 1600 × 1200 and ready for a 4× upscale with Best.

[`image-provenance.json`](image-provenance.json) has the exact sources, crops, commands, model
checksum, settings and file hashes.

## Other images

`marseille-detail-input.png` and `marseille-detail-output.webp` are the phone app's benchmark image
(`mobile/tools/bench_candidates.py`): a 160 × 80 detail and its 4× result from LocalSR Photo S in
LocalSR 0.7.1 on the CPU, with no added sharpening or colour changes. Photo by **Tim Ziegelbaum**,
Unité d’Habitation, Marseille,
[on Unsplash](https://unsplash.com/photos/modern-apartment-building-with-colorful-balconies-against-blue-sky-n4bofMDUS_Y),
used under the [Unsplash License](https://unsplash.com/license).

## Rights

The sea cliffs photo is by Hermes Reisner, and so are the photos in the design mockups in
[docs/design/](../design/). They are not under the repository's licence: © Hermes Reisner, all
rights reserved. This covers `cliffs-split.webp`, `localsr-window-light.webp` and
`localsr-window-dark.webp`, which show the photo, and every mockup that shows one of these photos.
[LICENSE-EXCEPTIONS](../../LICENSE-EXCEPTIONS) says the same.

The wordmark files are by Hermes Reisner and fall under the repository's licence terms,
[LICENSE](../../LICENSE) and [LICENSE-EXCEPTIONS](../../LICENSE-EXCEPTIONS). Those terms give no
rights to the LocalSR name or logo (section 7(e)), and so none to the wordmark files either. The
Marseille photo stays under the Unsplash License. Host Grotesk is by The Host Grotesk Project
Authors, under the SIL Open Font License 1.1, as [THIRD_PARTY_NOTICES.md](../../THIRD_PARTY_NOTICES.md)
says.
