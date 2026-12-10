# Target size: how a photo reaches an exact size

A photo can be asked for a size in pixels (a long edge, a width or a height) or a print size at a
PPI, instead of a factor. This page records what the engine does and the measurements the choices
rest on. The code is `src/localsr/core/target_size.py` (the size of each photo and the way to it),
`resolve_target` in `src/localsr/worker/image_job.py` and the save in `ImageManager`.

## What the engine does

- The size is a box in pixels. The photo is fitted into it with its aspect kept and never
  cropped, so the side that reaches its limit first ends exactly on it (whole-number arithmetic,
  halves rounded up, the same in Python, Rust and TypeScript:
  `tests/fixtures/target-size-cases.json`). Long edge N is the box N × N, width W the box W × nothing,
  height H the box nothing × H, a print size the sheet's two sides in pixels at its PPI, turned
  to follow the photo (a 30 × 20 cm sheet is 3543 × 2362 px for a landscape photo and
  2362 × 3543 px for a portrait one, and 2362 × 2362 px for a square one).
- Each photo of a batch is resolved from its own oriented pixels. A long edge of 3000 px gives a
  portrait and a landscape photo 3000 px on their long side; a width of 3000 px is the width of a
  portrait photo too, which then ends taller than 3000 px. For a mixed batch the long edge is the
  setting that does what is expected.
- A target under 5 % above the photo's size, or at or under it (both sides under 21/20 of the
  photo's; a factor of exactly 1.05 runs the model) only resizes it: no model runs, not even a
  main model that has a mode at the same size, and a photo that only fixes something first runs
  just those fixes. A model run for a change of a few per cent would be 16 times the pixels on a
  native x4 model, and the Lanczos resample is the same picture at that size. A larger target runs the main model at its own scale, and
  the save resizes the result to the exact pixels with Lanczos, down when the model enlarged more
  than the target needs and up when it enlarged less. A main model with an x2 and an x4 mode
  (Kandinsky ImageSR) runs the smallest of them that reaches the enlargement (x4 beyond 2×; the
  most it takes is 4× and the most a target asks for is 16×).
- Print sizes never crop: a 4:3 photo at 20 × 30 cm ends 30 × 22.5 cm (the sheet is a box the
  photo fits into), with the PPI of the sheet written. The row shows the real size for one photo.
- The size is checked before any inference against what the output format stores: WebP 16383
  pixels on a side and JPEG 65500 (Pillow refuses more, after the whole model run); PNG, TIFF
  and HEIC hold the 65535 LocalSR allows (HEIC checked to 65535 pixels wide with the macOS
  encoder). The check covers a target (`resolve_target`, and the host's size validation for a
  long edge, width or height) and a plain ×2/×3/×4 output (`require_image_room`).
- The 1 gigapixel cap (`MAX_OUTPUT_PIXELS`) is not a memory promise. Before inference the engine
  estimates what the save holds (`save_memory_bytes` in `core/disk_space.py`: per pixel 5 bytes
  for the model's picture plus 7 for a resize at 8 bits, 15 plus 40 at 16 bits, WebP +6, alpha
  +1 or +8) and refuses a save above 70 % of the computer's memory, saying the size, the bit
  depth and the memory. The numbers are peak resident memory measured on a 27 MP picture saved
  at 61 MP (8-bit PNG/JPEG/TIFF 8.2 bytes per output pixel, WebP 13.8, 16-bit PNG 44.7, 16-bit
  TIFF 37.3), rounded up. On a 16 GB Mac a 1 GP 8-bit save passes (about 8 GB) and a 16-bit one
  is refused from about 250 MP.
- A RAW photo's size is read from the file (`rawpy` sizes), not by developing a preview.
- The finished job says what it did (`Made at ×4 and resized to 3000 × 2250 px (×3.00 of the
  photo).` or `Resized to 1500 × 1000 px; no model ran.`).
- The PPI is written whether or not the source's metadata is kept: JPEG (JFIF density and the EXIF
  resolution tags), PNG (`pHYs`, in pixels per metre, and the same EXIF tags), TIFF and 16-bit TIFF
  (`XResolution`, `YResolution`, `ResolutionUnit` inch), 16-bit PNG (`pHYs`), WebP (the EXIF
  resolution tags, as WebP has no density field) and HEIC (macOS makes it from the TIFF that
  carries the density; `sips` reports it back). Without a target no density is written, as before.
- The photo batch lane of the Mac (`image_batch_v1`) leaves a target job to the normal runner,
  which resolves each photo itself. Video has no target size: its encoders need even sides, and
  a clip is sized by its model's factor or its `target_resolution`.

## Measurements

Ground truth: the central 2880 × 1920 of a CC0 photo, reduced 2:1 with a box filter to
1440 × 960. The source for a factor f is that picture reduced by f (box filter), so every
candidate is brought to exactly 1440 × 960 and compared with the real picture. Four CC0 photos
from Wikimedia Commons, all CC0 1.0 (the page, author and SHA-256 of each are in the lane's notes,
`Notes/070-work/small/photos/sources.json`): Gravel Stones (Saral Shots), Cotoneaster foliage, Ehrenbach
(Gerda Arendt), Cromer beach sand 2016 01 (Annajohepworth) and Clothes line in use, Nowa Huta
(Mateusz Konieczny). Metrics against the ground
truth: PSNR, SSIM (Gaussian window, luma), LPIPS (AlexNet; lower is better) and the sharpness
ratio (standard deviation of the Laplacian of the result over that of the ground truth; 1 is as
sharp as the real picture). Models on the CPU of a shared Linux machine, so the times are rough;
Kandinsky ImageSR (Q8, Creativity 4) on the Mac's GPU, on two of the photos (the foliage and the
clothes line), with the Mac shared with other work, so its times are rough too.

Each table is the mean over the photos named in its second column.

#### RealPLKSR ×4 (4xNomosWebPhoto), factor 1.5

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 32.47 | 0.9150 | 0.149 | 0.44 |
| no model, Lanczos | 4 | 32.94 | 0.9231 | 0.141 | 0.47 |
| model, then area | 4 | 31.89 | 0.9145 | 0.068 | 0.82 |
| model, then bicubic | 4 | 32.07 | 0.9195 | 0.068 | 0.82 |
| model, then Lanczos | 4 | 31.80 | 0.9178 | 0.069 | 0.92 |
| model, then bilinear | 4 | 30.77 | 0.8950 | 0.076 | 1.08 |

model pass: 52.2 s (ddp CPU)

#### RealPLKSR ×4 (4xNomosWebPhoto), factor 2

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 30.52 | 0.8677 | 0.236 | 0.35 |
| no model, Lanczos | 4 | 30.81 | 0.8753 | 0.281 | 0.37 |
| model, then area | 4 | 29.98 | 0.8655 | 0.098 | 0.82 |
| model, then bicubic | 4 | 30.15 | 0.8711 | 0.105 | 0.76 |
| model, then Lanczos | 4 | 29.85 | 0.8656 | 0.101 | 0.85 |
| model, then bilinear | 4 | 29.98 | 0.8655 | 0.098 | 0.82 |

model pass: 25.4 s (ddp CPU)

#### RealPLKSR ×4 (4xNomosWebPhoto), factor 3

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 27.89 | 0.7644 | 0.418 | 0.19 |
| no model, Lanczos | 4 | 28.10 | 0.7722 | 0.434 | 0.20 |
| model, then area | 4 | 27.64 | 0.7777 | 0.159 | 0.60 |
| model, then bicubic | 4 | 27.47 | 0.7730 | 0.159 | 0.64 |
| model, then Lanczos | 4 | 27.30 | 0.7673 | 0.152 | 0.70 |
| model, then bilinear | 4 | 27.57 | 0.7746 | 0.160 | 0.62 |

model pass: 11.6 s (ddp CPU)

#### RealPLKSR ×4 (4xNomosWebPhoto), factor 6

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 24.46 | 0.5838 | 0.623 | 0.07 |
| no model, Lanczos | 4 | 24.65 | 0.5893 | 0.637 | 0.07 |
| model, then area | 4 | 23.88 | 0.5769 | 0.280 | 0.50 |
| model, then bicubic | 4 | 23.87 | 0.5781 | 0.346 | 0.38 |
| model, then Lanczos | 4 | 23.75 | 0.5723 | 0.338 | 0.40 |
| model, then bilinear | 4 | 24.15 | 0.5890 | 0.371 | 0.31 |
| model twice, then area | 4 | 22.95 | 0.5437 | 0.276 | 0.82 |
| model twice, then Lanczos | 4 | 22.69 | 0.5326 | 0.282 | 0.92 |

model pass: 2.8 s (ddp CPU), second pass 52.7 s

#### Real-ESRGAN x2plus ×2, factor 2

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 3 | 30.72 | 0.8623 | 0.245 | 0.34 |
| no model, Lanczos | 3 | 31.02 | 0.8704 | 0.290 | 0.36 |
| model, then area | 3 | 27.89 | 0.7911 | 0.223 | 0.49 |
| model, then bicubic | 3 | 27.89 | 0.7911 | 0.223 | 0.49 |
| model, then Lanczos | 3 | 27.89 | 0.7911 | 0.223 | 0.49 |
| model, then bilinear | 3 | 27.89 | 0.7911 | 0.223 | 0.49 |

model pass: 16.8 s (ddp CPU)

#### Real-ESRGAN x2plus ×2, factor 3

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 27.89 | 0.7644 | 0.418 | 0.19 |
| no model, Lanczos | 4 | 28.10 | 0.7722 | 0.434 | 0.20 |
| model, then area | 4 | 25.80 | 0.6865 | 0.271 | 0.41 |
| model, then bicubic | 4 | 25.90 | 0.6910 | 0.323 | 0.30 |
| model, then Lanczos | 4 | 25.84 | 0.6888 | 0.314 | 0.32 |
| model, then bilinear | 4 | 25.98 | 0.6911 | 0.350 | 0.25 |
| model twice, then area | 4 | 25.09 | 0.6762 | 0.313 | 0.40 |
| model twice, then Lanczos | 4 | 24.93 | 0.6720 | 0.302 | 0.46 |

model pass: 5.8 s (ddp CPU), second pass 24.8 s

#### Real-ESRGAN x2plus ×2, factor 4

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 26.35 | 0.6853 | 0.510 | 0.13 |
| no model, Lanczos | 4 | 26.55 | 0.6926 | 0.528 | 0.13 |
| model, then area | 4 | 24.17 | 0.5954 | 0.343 | 0.60 |
| model, then bicubic | 4 | 24.57 | 0.6154 | 0.406 | 0.20 |
| model, then Lanczos | 4 | 24.51 | 0.6128 | 0.413 | 0.21 |
| model, then bilinear | 4 | 24.65 | 0.6169 | 0.443 | 0.16 |
| model twice, then area | 4 | 23.71 | 0.5980 | 0.365 | 0.37 |
| model twice, then Lanczos | 4 | 23.71 | 0.5980 | 0.365 | 0.37 |

model pass: 4.3 s (ddp CPU), second pass 14.2 s

#### Real-ESRGAN x4plus ×4, factor 2

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 30.52 | 0.8677 | 0.236 | 0.35 |
| no model, Lanczos | 4 | 30.81 | 0.8753 | 0.281 | 0.37 |
| model, then area | 4 | 28.07 | 0.8325 | 0.189 | 0.67 |
| model, then bicubic | 4 | 28.16 | 0.8365 | 0.194 | 0.64 |
| model, then Lanczos | 4 | 28.01 | 0.8342 | 0.189 | 0.71 |
| model, then bilinear | 4 | 28.07 | 0.8325 | 0.189 | 0.67 |

model pass: 46.8 s (ddp CPU)

#### Real-ESRGAN x4plus ×4, factor 3

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic | 4 | 27.89 | 0.7644 | 0.418 | 0.19 |
| no model, Lanczos | 4 | 28.10 | 0.7722 | 0.434 | 0.20 |
| model, then area | 4 | 26.21 | 0.7357 | 0.275 | 0.45 |
| model, then bicubic | 4 | 26.14 | 0.7342 | 0.271 | 0.48 |
| model, then Lanczos | 4 | 26.05 | 0.7316 | 0.264 | 0.52 |
| model, then bilinear | 4 | 26.18 | 0.7335 | 0.275 | 0.46 |

model pass: 27.4 s (ddp CPU)

#### Kandinsky ImageSR 2.0 Q8, Creativity 4

| candidate | photos | PSNR dB | SSIM | LPIPS | sharpness |
| --- | ---: | ---: | ---: | ---: | ---: |
| no model, bicubic, 1.5× | 2 | 29.61 | 0.9049 | 0.143 | 0.46 |
| no model, Lanczos, 1.5× | 2 | 30.17 | 0.9163 | 0.137 | 0.49 |
| no model, bicubic, 3× | 2 | 24.84 | 0.7086 | 0.446 | 0.18 |
| no model, Lanczos, 3× | 2 | 24.96 | 0.7160 | 0.459 | 0.19 |
| 1.5×: (b) mode ×1, then area | 2 | 24.65 | 0.7452 | 0.105 | 0.94 |
| 1.5×: (b) mode ×1, then bicubic | 2 | 25.12 | 0.7635 | 0.126 | 0.75 |
| 1.5×: (b) mode ×1, then lanczos | 2 | 24.78 | 0.7521 | 0.138 | 0.81 |
| 1.5×: (a) mode ×2, then area | 2 | 26.81 | 0.8381 | 0.121 | 0.93 |
| 1.5×: (a) mode ×2, then bicubic | 2 | 26.41 | 0.8283 | 0.128 | 1.00 |
| 1.5×: (a) mode ×2, then lanczos | 2 | 25.97 | 0.8143 | 0.131 | 1.11 |
| 3×: (b) mode ×2, then area | 2 | 22.10 | 0.6040 | 0.222 | 0.79 |
| 3×: (b) mode ×2, then bicubic | 2 | 22.17 | 0.6106 | 0.279 | 0.61 |
| 3×: (b) mode ×2, then lanczos | 2 | 21.91 | 0.5976 | 0.282 | 0.65 |
| 3×: (a) mode ×4, then area | 2 | 23.07 | 0.6299 | 0.201 | 0.90 |
| 3×: (a) mode ×4, then bicubic | 2 | 22.79 | 0.6176 | 0.204 | 0.97 |
| 3×: (a) mode ×4, then lanczos | 2 | 22.47 | 0.6011 | 0.211 | 1.09 |

f=1.5, x1: 49 s, 1 tiles (Mac GPU)

f=1.5, x2: 185 s, 6 tiles (Mac GPU)

f=3, x2: 30 s, 1 tiles (Mac GPU)

f=3, x4: 180 s, 6 tiles (Mac GPU)


## Decisions

- **The resize after a model that enlarged too much (down) keeps Lanczos, what the 3× path always
  used.** From the ×4 result of RealPLKSR to ×3 it had the lowest LPIPS (0.152 against 0.159 for
  bicubic and for area; on three of the four photos, area is ahead on the sand) and the sharpest
  result (0.70 of the ground truth's sharpness against 0.64 and 0.60); for Real-ESRGAN x4plus it
  had the lowest LPIPS on all four photos (0.264 against 0.271 and 0.275). Area and bicubic win SSIM
  and PSNR by about 0.01 and 0.3 dB and look softer in the crops. At ×2 and ×1.5 the kernels lie
  within 0.007 LPIPS of each other. For Kandinsky ImageSR the three differ by less than 0.01 LPIPS
  (0.201 to 0.211), not enough for a kernel of its own.
- **A model with several modes runs the smallest mode that reaches the enlargement and the result is
  resized down (a), not the largest mode that does not and resized up (b).** Kandinsky ImageSR at
  3× (modes ×1, ×2, ×4): ×4 then Lanczos has LPIPS 0.211 against 0.282 for ×2 then Lanczos up, PSNR
  22.5 against 21.9 dB, sharpness 1.09 against 0.65 (the ground truth is 1), and the crops show the
  ×2 result soft and with invented shapes. At 1.5×: ×2 against ×1 0.131 against 0.138 LPIPS, 26.0
  against 24.8 dB, SSIM 0.814 against 0.752. The price is time: on an M1 Pro (Q8, 480 × 320 source)
  180 s against 30 s at 3×, 185 s against 49 s at 1.5×, because the ×4 mode makes six tiles where
  the ×2 mode makes one. That is what the existing 3× path did (×4, resized), so nothing changes
  for the factors Upscale offers; the new part is a size between them: 1.5× takes the ×2 mode and 2.2× the ×4 mode.
- **A model with one scale runs it, whatever the target (c is a special case of a).** A larger
  target than the model's scale is reached by resizing its result up with Lanczos (b). Area is
  rejected although it has the lowest LPIPS up from ×2 or ×4: from 2× to 4× it is pixel replication
  and the crops show the steps; bicubic is within 0.01 of Lanczos in LPIPS and sharpness (0.346
  against 0.338 and 0.38 against 0.40 at 6×), so the kernel the save already used stays. A second
  model pass (d) is rejected: it lowers LPIPS at 6× from a ×4 model (0.282 against 0.338) and at 4×
  from a ×2 model (0.365 against 0.413), hardly at 3× from a ×2 model (0.302 against 0.314), costs
  0.8 to 1.1 dB PSNR and SSIM each time, takes 19 times as long as the first pass at 6× and 3 to 4
  times from a ×2 model, and the output at the model's scale twice over (×16 for two ×4 passes)
  would be a memory map of 9 GB for a 12 MP photo against 0.6 GB at ×4. A ×4 model is the answer to
  a size well above a ×2 model's: at 3× Real-ESRGAN x4plus (LPIPS 0.264) beats the ×2 model resized
  up (0.314) and run twice (0.302).
- **A target not larger than the photo, or under 5 % above it, is a resize, with no model** (the
  photo is resampled with Lanczos; the fixes the job has still run first). The 5 % came from the
  cost, not from a quality curve: the smallest model mode is ×2, so even 1.03 would run 4 to 16
  times the pixels and then resize them down, for a result the resample matches at that size. That was the brief, and there is nothing to
  measure against: the real picture is the photo itself. A model run for such a target would cost
  minutes to make what the reduction takes away again.

