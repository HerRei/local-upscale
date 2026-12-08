# Documentation images

## Before and after

The README uses `marseille-detail-input.png` and `marseille-detail-output.webp`:
the same crop before and after a 4× upscale with LocalSR Photo S, the Quick
model for photos since 0.6.0 (by Hermes Reisner, CC BY 4.0, trained on CC0
photos). The output is actual inference with LocalSR 0.7.1 on the CPU, encoded
as lossless WebP, with no added sharpening or colour changes.

Photo: **Tim Ziegelbaum**, Unité d’Habitation, Marseille,
[on Unsplash](https://unsplash.com/photos/modern-apartment-building-with-colorful-balconies-against-blue-sky-n4bofMDUS_Y),
used under the [Unsplash License](https://unsplash.com/license).
The 160 × 80 input detail corresponds to a 640 × 320 output detail.

Exact source, crop, model checksum, device, settings and asset hashes are in
[`image-provenance.json`](image-provenance.json).

## Window

`localsr-window-light.webp` and `localsr-window-dark.webp` show the window of
LocalSR 0.7.1 in light and dark appearance, 2880 × 1800, lossless WebP. They
are rendered from the app's own interface code in its test harness, with a
stand-in for the engine set to a Mac whose engine is ready, not captured from a
running copy. The photo is a 984 × 564 crop of a painted ceiling taken by
Hermes Reisner on a Sony a6600 at ISO 6400, with Best (LocalSR Photo M) and the
Noise fix selected.
