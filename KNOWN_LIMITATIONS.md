# Known limitations

These apply to v0.7.4-beta. Please read them before starting a long job.

## Platforms

- Published packages: macOS on Apple Silicon (v0.7.4-beta); Windows CPU, DirectML
  and NVIDIA CUDA installers and Linux CPU (AppImage and `.deb`), AMD ROCm and NVIDIA CUDA
  AppImages, plus portable `.zip` copies for all three platforms (v0.7.4-beta; image editing
  is tested only on the Mac). The CUDA and DirectML editions are **untested**: CUDA has never
  run on an NVIDIA GPU (the app labels it Labs), and DirectML's NAFNet denoising results still
  miss the accuracy tolerance. Intel XPU packages are held back; [Platforms](docs/platforms.md)
  explains why.
- The CUDA engine needs compute capability 7.5 or higher (Turing, including the
  RTX 20 series) and NVIDIA driver 580 or newer. When the driver reports only
  older NVIDIA cards, or a driver older than 580, LocalSR skips CUDA and recommends
  DirectML on Windows, ROCm beside an AMD card on Linux, or CPU on Linux, with a
  message naming the card or asking to update the driver. The card verdict is kept
  in `gpu-verdict.json`, so a slow `nvidia-smi` at a later start gives the same
  answer. If the copy has no compatible engine, download or import one under
  **Settings → Performance → Engine**. Older drivers that cannot report compute
  capability (before about 510) whose driver version cannot be read leave the usual
  engine selection in place.
- The CUDA and ROCm editions are several gigabytes and come in parts that must be
  downloaded into one folder (see the download page).
- The macOS build is the most tested. The Windows and Linux packages pass the
  codec policy and an automated smoke test of the installed app, but this release
  has not been run through the manual desktop checks on those systems.
- Every direct download updates itself; the Microsoft Store edition, when it ships,
  updates through the Store. From 0.7.0, updates reuse unchanged engine chunks (and on
  macOS, unchanged `.app` bundle chunks) from the installed copy using signed chunk
  stores, falling back to full archives when needed; updating from 0.6.x into 0.7.0 still
  runs the 0.6.x updater and downloads the full packages. The Windows installers are not
  code-signed, so SmartScreen warns before one runs; the Microsoft Store edition is signed
  by the Store.
- A working launch does not prove GPU compatibility. Some operators fall back to
  the CPU (for example `aten::roll` on DirectML), and drivers vary.
- On Apple Silicon, the first job with a Neural Engine model (Quick photo, Real-ESRGAN,
  JPEG cleanup, Best photo) and tile size spends up to about a minute preparing it,
  using up to about 4 GB of memory while it does.
  Its results differ from the GPU path by FP16 rounding, and only the M1 Pro has
  been measured; newer Macs choose between the Neural Engine and the GPU on their
  first tile.

## Media formats

- On macOS, H.264, HEVC and AAC — most phone and camera videos — open through
  the system's own codecs. WMV, DivX, FLV and H.263 still need an FFmpeg you
  install yourself, and on Windows and Linux so does every patent-licensed
  format. An FFmpeg on your PATH or in Homebrew is used automatically; LocalSR
  shows the install command when a file needs one. The reasons are in
  [Media formats and licensing](docs/licensing-media.md).
- HEIC/HEIF and JPEG XL photos open on macOS only, where the system decodes
  them; Windows and Linux would need an HEVC decoder LocalSR does not ship.
  Animated GIFs and HEIC bursts use their first image.
- DNG output keeps what LocalSR worked on: the picture developed from the RAW file, carried
  back into the camera's colours. A RAW editor can change exposure, white balance and tone
  freely, but the highlights LibRaw clipped when it brightened the picture (about 1 % of the
  pixels) and colours outside sRGB are gone, and the noise reduction and sharpening are baked
  in. The file is uncompressed (about 6 bytes per pixel) and limited to 4 GB, so a photo larger
  than about 700 megapixels at its output size cannot be saved as a DNG. A DNG made from a DNG
  source, or from a camera LibRaw has no colour matrix for, carries no camera profile of its
  own: the colours are right, but the editor shows its white balance as 6500 K. A photo that is
  not a camera RAW is saved as a 16-bit TIFF when DNG is chosen. The camera maker's default crop is
  carried as the DNG's crop for the cameras LibRaw knows it for (Sony, Fujifilm and others), not
  for photos that came as DNG or that LibRaw turns. Compare shows a DNG result up to 179
  megapixels at full size and says so above that (the preview still works). The file is checked with
  exiftool, LibRaw and Apple's RAW engine; Lightroom, Capture One and darktable have not been
  tried.
- The default video format, Automatic, writes HEVC with the Mac's hardware encoder
  for SDR MP4 exports and AV1 everywhere else. Some older players and editors cannot
  open AV1; VP9 and lossless FFV1 are built in. Choosing H.264/HEVC explicitly uses
  macOS's encoders (MP4 only) or your FFmpeg, from a temporary lossless copy that
  needs extra disk space, except whole clips on macOS, which stream straight in.
- The built-in video decoder opens local files only; it does not fetch network playlist segments.
- On Linux, comparing videos with different frame rates can show one side a frame
  early after a frame step or seek; playback and same-rate comparisons stay in step.
- Interlacing is deinterlaced when the file is tagged, when a field order is set by
  hand in the Scan row, or when the scan check finds it. The scan check reads only the
  first 120 frames (about four seconds): a video that opens on a still title says
  "unclear" and is kept as it is, and one that mixes film and video later on is treated
  as what its start is. Film (inverse telecine) undoes a regular 3:2 pulldown to
  23.976 fps, and runs only on frames at 29.97 or 30 fps (by the file's rate and its
  timestamps); a broken cadence (edits made after the pulldown) leaves a few frames
  deinterlaced instead of matched. At other rates the check pairs fields that match but
  drops no frame, and 2:2 or other pulldowns are not undone. A pulldown that was
  field-matched already but kept its repeated frame (one in five) is found as film from
  that repeat. A video LocalSR cannot decode is checked on its first 120 frames, which
  the system codecs or your FFmpeg convert first; a check stops after 60 s. On macOS, a clip the system decoder opens
  carries no field flags, so Double rate there assumes top field first: set the order
  by hand if motion jumps back and forth. DVD menus, disc images and encrypted media are
  out of scope.
- A `.mov` extension says little about compatibility: the codec, colour metadata,
  transforms and audio tracks all matter. Spatial audio and unsupported tracks
  are dropped with a warning.
- **10-bit SDR video, ProRes 422 HQ and image sequences.** 10-bit SDR export runs on
  the frame-by-frame engine and requires a 10-bit format (HEVC, AV1, VP9, FFV1 or
  ProRes 422 HQ); De-flicker, frame interpolation and Colour work on 8-bit pictures
  and are disabled in 10-bit mode. Exporting an 8-bit source as 10-bit retains
  source quantization. ProRes 422 and 422 HQ require macOS (AVFoundation) or a
  user-installed FFmpeg (`prores_ks`); ProRes 4444 and DNxHD/DNxHR are not offered.
  Image sequences accept and export 8- and 16-bit integer PNG and TIFF only (EXR
  and alpha-preserving sequence export are not supported), unprofiled stills are
  treated as SDR RGB, separate 48 kHz PCM WAV soundtracks are written on export and
  not re-attached on import, and sequence output was verified with ffprobe and
  decoders rather than Premiere or After Effects.

## Time and memory

- Video is not real time. A five-minute 480p clip upscaled 2× with SPAN took
  about 100 minutes on a Radeon RX 9060 XT. High-resolution video can take hours
  or days, and a complete multi-minute 4K export has not been exercised yet.
- Memory use depends on the model, the output size and the clip. 16 GB of GPU
  memory does not guarantee that a SeedVR2 job fits; the FP8 download is smaller,
  but the working memory is not. Try a short clip at a modest output size first.
  The Light size (Q4, 2.0 GB) needs the least: in our tests it gave the same result as Full
  detail. On a 16 GB M1 Pro a 5-frame 1080p clip (VAE tile 128) peaked at 6.6 GiB and took about
  59 seconds per frame; a 13-frame 1080p clip took about 93 seconds per new frame, peaked
  at 6.6 to 7.2 GiB and swapped to disk. On a 16 GB RX 9060 XT with the app's low-memory plan a
  29-frame 1080p clip took about 22 seconds per new frame, with 5.6 GiB of graphics memory and
  7.1 GiB of system memory (in an earlier run Full detail needed 15.4 GiB and FP8 9.1 GiB of
  system memory, at the same graphics memory). Those are single measurements of one clip length
  and output size, not a guarantee for yours.
  The 7B Q4 and 7B Sharp Q4 sizes (4.8 GB each) need more system memory. On the same RX 9060 XT
  and plan, a 29-frame 1080p clip needed 5.8 GiB of graphics memory and 11.3 GiB of system
  memory and took about 22.4 (7B Q4) and 22.7 (7B Sharp Q4) seconds per new frame, the 3B's
  22.1. On a 16 GB M1 Pro both ran out of memory at 1080p (the job stopped after about 85
  seconds; a 13-frame clip). At 1280 × 720 they finished at about 51 seconds per new frame
  (3B Q4: 43 seconds) with a peak of 7.4 GiB and a lot of swapping, and at 1600 × 900 the 7B
  took about 77 seconds per new frame with a peak of 9.3 GiB and heavy swapping. A Mac with
  24 GB is listed as the smallest for them, but no 24 GB Mac was measured.
- On AMD graphics cards (ROCm) the first SeedVR2 run at a new size compiles GPU kernels, which
  takes several minutes: a SeedVR2 photo took 673 seconds the first time and 34 seconds after,
  on a 16 GB RX 9060 XT. Later runs at that size are fast, so do not cancel a job that looks
  stuck at its start.
- A source image, RAW photo or video frame may have at most 178,956,970 pixels
  (about 179 megapixels). The limit also applies to the RAW sensor size and video decoding. Larger inputs are refused before pixel conversion. The output has 16
  times as many pixels at ×4, so a source far below that limit can already be too large
  for the memory of the computer.
- Frame interpolation adds processing and memory costs. Interpolating before the
  upscale requires upscaling more frames; after the upscale runs interpolation at
  the larger output size. 1080p and 4K Mac performance and memory use have not
  yet been validated.
- Slow motion is saved without sound and subtitles. A player that ignores frame times and
  trusts the header plays it right; an editor that assumes a constant rate on a
  variable-rate source may not. The viewer takes a result at least 1.5 times as long as its
  original for slow motion, so a result whose original was replaced on disk by a shorter file
  opens in Enhanced only.
- Stabilise corrects the camera's shift and turn between frames and enlarges the picture
  by 3, 5 or 8 % (Light, Medium, Strong) so that no edge of the source shows; the video
  keeps its size, so that part of every frame is cut off. It does not remove the wobble of
  a rolling shutter or blur that the shake left in single frames, it cannot be used while
  HDR is kept, and a scene cut starts a new path. It costs extra time and holds back a
  second or two of frames while it looks ahead.
- Temporal denoise averages a frame with up to four frames on each side, so it holds back that
  many frames while it looks ahead and never averages across a cut. It follows motion with
  optical flow: fast motion, motion blur, objects that turn or are uncovered, and flicker
  that changes whole frames are kept as they are rather than averaged, so noise stays on
  them and a moving object is only denoised where it moved little. It measures the noise
  from the frames, so a clip with almost none is left almost unchanged, and noise that is
  the same in neighbouring frames (compression blocks, a fixed-pattern sensor) is not
  noise to it. It cannot be used while HDR is kept, and the preview patch does not show it.
  On 4K video, motion estimation runs per neighbour pair (measured on an M1 Pro at
  about 1.36 s per frame at strength 75 and 1.65 s at 100, ~1.4–1.5 GB RAM).
- Film grain on video is added to the finished frames and compressed with them: at the same
  quality setting a clip with grain is several times the size of one without, and a coarser
  grain (size 3) is the cheaper of the two. The live preview while a video exports shows
  the frames before the grain. On photos with grain size above 1 px, grain generation uses
  a full-image float buffer rather than row bands (adding about 1.8 GB on a 50 MP photo).
- **Preview on photo and Video section preview.** Preview on photo works on photos only
  and skips steps that act on the whole photo or change transparency (Remove objects,
  Text, Remove background). Video section preview writes clips into LocalSR's cache
  (`sections/`, with its own cache cap); retrying a failed section preview on the CPU is
  refused because the cache folder is not a user-granted output folder.
- Estimates are measured from completed tiles and frames, so they appear only
  after the first results and change with the scene.

## Restoration quality

- AI restoration invents detail. Inspect text, faces and fine structure, and keep
  your originals; LocalSR never overwrites a source file.
- Interpolated motion can contain artifacts, especially around occlusions, fine
  detail and cuts. Cut and repeated-frame detection are heuristics and can miss.
  Interpolation is unavailable with SeedVR2 and HDR preservation.
- HAT HDR preservation is experimental: the models were trained on SDR, so HDR
  perceptual quality and temporal stability are unverified. SeedVR2 exports SDR.
- SDR to HDR is a fixed, standard curve (Report ITU-R BT.2446-1 Method C), not a model:
  it brightens highlights by their level alone, so it cannot tell a lamp from a white
  wall, and large clipped areas (an overexposed sky) become large bright areas at high
  strength. Colours stay within BT.709; nothing is made more saturated than the source.
  The source is taken to be BT.709 (also for BT.601 standard-definition video, whose
  primaries differ slightly). It runs with the frame-by-frame engine only and needs a
  10-bit export (HEVC, AV1, VP9 or FFV1; not H.264 or ProRes). HDR10 metadata: HEVC gets
  the mastering display and the measured MaxCLL/MaxFALL; AV1 gets the mastering display
  only (its encoder starts before the light levels are known); VP9 and FFV1 carry the
  BT.2020/PQ colour tags only. HEVC through your FFmpeg gets the metadata from x265 only,
  not from a hardware encoder. HLG export on macOS is tagged Dolby Vision 8.4 by the
  system encoder. A video that is already HDR skips the step: it stays HDR when HDR is
  kept, and is saved as SDR when the HDR setting converts to SDR.
- NAFNet can produce unstable results on some scanned documents and, seen once,
  on a noisy photo; SPAN can on some periodic high-contrast patterns. LocalSR
  detects this. For NAFNet it first retries the failing region on a wider crop,
  then mirrored left-right, then turned 180 degrees. It refuses to write the
  output, rather than saving a broken file, only when all of that also fails.
  SPAN gets the same retries. Before the mirrored retry, two of eleven scans in
  the reproduction set were rejected; that count has not been measured again.
- **RealPLKSR Denoise** (the model for noisy photos) shares the whole photo's brightness statistics
  between its tiles on the Apple GPU, CUDA, ROCm and the CPU; on a DirectML or OpenVINO graphics
  card it runs as an ONNX program that cannot, so on a very noisy photo a faint step in tone can
  show on the tile borders there (seen on a Mac before it did this; not measured on Windows).
- **Faces** (the step that restores each face with LocalSR's own face model; it appears with the
  model) leaves a face alone when its eyes are closer than 20 px or when it is not among the 24
  largest of a picture, and says so in the job's note. The detector (BlazeFace and the face mesh of
  Google's Face Landmarker bundle) also answers to a painted or animal face now and then (an
  animal in a daguerreotype counted as a face before its confidence limit was raised), to hats and
  heavy occlusion by missing the face, and to faces turned more than about 60 degrees by giving
  poor alignment. HDR video is not given to the step. On a video the faces are tracked (found every
  sixth frame, followed in between, steadied and faded in and out); a face that leaves and returns
  starts a new fade. The face model itself changes who a face looks like less than a generative
  model does, but it can still alter a face on a bad source, which is why the strength can be
  turned down. The two HAT face companions of earlier builds are gone and a user's own copy is not
  used by Faces.
- **Colour** (DDColor) works on photos and black-and-white videos; a video that
  already has colour skips it. Colour is refused on a video whose HDR is preserved.
  On DirectML and OpenVINO devices DDColor runs on the CPU, and on Apple Silicon
  with Neural Engine enabled it runs on the Apple GPU via PyTorch.
- Colour needs a 912 MB model download. Colours are a guess; skies can come out pink.
- **Dust & scratches** repairs only the places you paint. Painted marks up to about 8 px
  wide are filled from the pixels right beside them (OpenCV's Telea method). Wider marks are
  filled by MI-GAN, a 28 MB model downloaded with the first start that has paint: it
  continues the surroundings into the gap, taking about a quarter of a second on the CPU for
  each group of nearby marks, so a photo with many large marks takes some seconds longer.
  What counts is the painted width: a hairline painted with a wide brush is filled as a wide
  mark (in tests MI-GAN did better than Telea there too). A mark across a face, lettering or
  other fine detail can still come out wrong, and a large mark on a perfectly smooth gradient
  can show faint texture. Marks are strokes, so a scratch painted in four strokes counts as
  four marks. The window and the host draw the paint separately and can differ by a pixel at
  a stroke's edge; the result follows the host. On a trackpad, move the picture with Space
  held or the zoom controls while painting. Videos cannot be repaired.
- **Remove objects** fills the places you paint over an object, each object in a window about
  twice its size around it. Classic (no model) copies patches from that window at full
  resolution: it is good for thin things (cables, posts, small signs, specks on plain ground,
  objects up to about 48 px thick) and poor for large objects, where it can copy another object
  of the photo into the gap or leave a flat patch. GAN uses MI-GAN at 512 px: plausible ground
  and walls, soft and sometimes smeared for objects larger than a few hundred pixels, because
  the window is reduced to 512 px and enlarged again. Automatic picks Classic for thin objects
  and the learned fill for thicker ones. There is no generative fill in 0.7.0: the engine
  carries the code for one, but no fill model is in the catalog, so it is never offered. Tried
  on photos with 512 to 768 px windows: FLUX.2 klein (4 steps) paints a new scene into the hole
  (a bush, a forest) instead of removing the object, and Flex.2 preview (the one real
  inpainting model, 20 steps) paints a new object (a second car, a flower) in most cases and
  removed people cleanly in one, at 15 to 75 minutes and 8 GiB per window on a CPU. Neither
  beat Classic and GAN, which at least invent nothing. Remove objects is now in the window
  (`Fill`: Automatic, Classic, GAN); the preview patch does not show the step.
  Videos are not supported.
  The host can also find marks itself (`find_marks`, docs/dust-detection.md): on smooth areas
  at the default it finds about half of the marks that change the picture by 25 grey levels or
  more and marks about 16 other places per megapixel; on fine texture (foliage, fabric, rough
  water) it finds few and stays quiet, a star in a night sky is a speck to it, and details such
  as eye highlights, teeth or window glints can be marked at the default and higher sensitivities
  (`Many marks. Check them first.` warns above 50 marks/MP from 20 marks on). Marks
  broader than about 20 pixels and faint ones are left to your brush. Found marks stay
  editable: strokes paint over and erase them. Loading the photo for `find_marks` peaks at
  about 2.2 GB at 24 MP and 3.5 GB at 50 MP.
- **Low light** (HVI-CIDNet) is Labs, for photos only, and has been measured on one machine (an
  M1 Pro). It looks at the whole photo reduced to about 1.9 megapixels whatever its shape
  (1600 × 1200 for a 4:3 photo, 1386 × 1386 for a square one), or 1.3 megapixels on a device
  with less memory for it and once more when the full size runs out of memory. It needs a device
  with about 7.8 GB of graphics memory (a Mac with 16 GB); on the CPU (also for DirectML and
  OpenVINO devices) about 10 GB of RAM. With less the row is disabled, with the reason. The
  limit on NVIDIA cards is derived from the Mac measurement and was not measured with CUDA, so a
  6 GB card is not offered. On the CPU a 12 MP photo takes about 7 s and up to 7.7 GB of system
  memory. Brightening brings out grain in the dark parts and can bring out the blocks of a
  strongly compressed JPEG. The preview patch analyses the photo as it was opened, so with Dust
  & scratches painted it can differ slightly from the result where a large bright mark was
  removed. The model was not tried on drawings.
- **Kandinsky ImageSR 2.0** is Labs, for photos only, and has been measured on two machines (an
  M1 Pro with 16 GB and an AMD RX 9060 XT with 16 GB, about 10 s a tile there; on AMD the first
  run at a new size compiles GPU kernels for several minutes, 492 s for the first tile). It redraws the photo: the fine detail it adds (hair, skin, fabric, brick)
  is made up to fit the photo, more of it at higher Creativity. Lettering too small to read
  turned into letter-like marks at 4 and 8, and at 8 a damaged sign's "903-A" became "9035A";
  clear lettering stayed as it was. At 8 small faces in a crowd got features of their own. It
  works in fixed 1024-pixel tiles of the result, each about half a
  minute on the M1 Pro (a 1 MP photo: about 1 minute at 1×, 3 minutes at 2×, 13 minutes at 4×),
  and with the Q8 weights it used up to about 12 GB of the Mac's memory, so other programs may
  be swapped out meanwhile. At 4× every Creativity, 0 included, drew whole faces from a few
  blurred pixels; at 8 they got deeper lines. It is not offered on the CPU, nor on DirectML, Intel or OpenVINO
  devices. The memory limits for NVIDIA and AMD cards come from the release's own measurements
  and were not measured by LocalSR. The preview patch runs the model on the square with its own
  tiles, so at a tile edge it can differ slightly from the saved photo. It takes no text
  prompt: the released model was trained without one and carries no text path.
- **Reflections** (WindowSeat) is Labs, for photos only, and runs on Mac and Linux, in the
  editing runtime LocalSR builds with its own change to stable-diffusion.cpp; the Windows
  editions use upstream's prebuilt runtime and do not offer it yet. On a graphics card it needs
  16 GB of memory for Large, 12 GB for Medium and 8 GB for Small; on an 8 GB card part of Small
  streams from system memory and is slower, and with less than 4 GB free on the card the job is
  refused. It was measured on one card (a 16 GB RX 9060 XT, Linux, Vulkan): 11 to 15 seconds
  per tile, so 25 to 34 seconds for a photo of two tiles, with a peak of 7.8 GiB of graphics
  memory for Small, 9.9 GiB for Medium and 12.9 GiB for Large.
  On a Mac it was measured on a 16 GB M1 Pro: Small and Medium run on a Mac with 16 GB when
  about 6.2 GB are free (4.2 GB for the runtime and LocalSR's 2 GB reserve for other apps). The
  runtime streams the model's weights from the file on disk and keeps as much of them in memory
  as LocalSR allows it; a tile took the same time (146 to 160 seconds) and came out
  byte-identical with a limit of 2.1 and of 7.85 GB, so LocalSR gives it 4.2 GB. With 7.85 GB
  the Mac began to swap and its free memory fell to 13 percent. Large has not been measured on
  a Mac and is not offered there. A tile takes about 2 minutes 40 seconds on that Mac, most of
  it the VAE, which runs on the CPU there (on the GPU one tile took about ten minutes). Only
  the 16 GB M1 Pro was measured; the time on other Macs is not known. The photo is worked on
  in the authors' tiles, squares of its short edge with at most four along each side, each seen
  by the model at 768 px: most photos take two tiles. The model's result is enlarged again for a photo larger than 768 px
  on its short edge (a 12 MP photo of 4000 × 3000 is seen at about a quarter of its size), so
  LocalSR takes the photo's own pixels, minus the layer the model removed, wherever the model
  changed the picture by less than 3 levels, and the model's enlarged result where it changed it
  by more than 8: on five test photos (1 to 12 MP) the fine detail kept in the unchanged areas
  rose from 24 to 91 percent of the original's (the model's result alone) to 77 to 101 percent,
  and its correlation with the original's from 0.37 to 0.78 to 0.80 to 0.92. Inside the areas
  where a reflection was removed the model's 768 px result is used, so they stay softer: 21 to
  70 percent of the original's fine detail on the same photos. The whole photo's brightness
  changes a little (between 2 levels brighter and 15 levels darker on those photos, mostly
  under 6; darker where a bright reflection was removed), and the Qwen VAE softens fine detail
  inside the changed areas. A tile seam
  was seen once. A photo of a reflection itself, in a mirror or on water, is left mostly as it
  is, and a photo without a reflection still costs its tiles. Small misses part of strong reflections. Every tile starts the runtime and loads the
  model again; after the first tile the system's file cache holds it. The preview patch runs the
  whole tiles under its square and waits for Update preview under Automatic. WindowSeat was
  trained, according to its paper, on the authors' rendered scenes together with photos from
  COCO and academic reflection-removal datasets, whose terms LocalSR has not re-checked.
- **Remove background** (BiRefNet; Result > Backgr. row, Remove) is for photos only, in
  Upscale & restore: the row does not appear for video or Edit. An engine that cannot do
  it says *This engine cannot remove backgrounds. Update LocalSR.* BiRefNet is a 444 MB
  download with the first start that removes a background. It finds one main subject and makes
  everything behind it transparent. It works the outline out at 1024 × 1024 pixels, so single
  hairs and other very fine edges are not followed exactly; the outline is then enlarged with
  the picture. The subject is found after Dust & scratches, Reflections and Low light, when they
  are ticked, and before the other fixes and the upscale. Transparency needs PNG, TIFF or WebP:
  a JPEG or HEIC choice is saved as PNG, and the Output line says so. The preview patch cannot
  show transparency: its Background chip says *This step changes transparency, which the preview
  patch cannot show.* A recipe does not save the
  Backgr. choice. The matte is one fixed 1024 × 1024 pass, whatever the photo's size. On the
  Apple GPU it runs in FP16 with Auto precision (measured on an M1 Pro: the same matte to within
  0.0002 mean alpha difference, 3.4 GiB held by the driver against 6.2 GiB in FP32, 14 % faster).
  A Mac with 8 GB gives LocalSR's GPU memory about 3.3 GiB (2.8 GiB with Safe memory mode), so
  there the pass sometimes does not fit; LocalSR then makes the matte on the CPU in FP32 and says
  so in the job's notes. That takes about 12 s on an M1 Pro and about 6 GiB of memory, so
  a Mac with 8 GB is slow while it runs; close other apps first.
- **Text** (Labs, in the Finish list; off at Same size and for resize-only targets) puts a
  photo's own lettering back into the result after the main model, so a model that redraws the
  picture cannot change it ("903-A" became "9035A" at Kandinsky's Creative). A small detector
  (PP-OCRv4, 4.7 MB, downloaded on first use before the main model starts, on the CPU) finds the
  lines; in the engine you can add text it missed and take out what is not text (the window has
  no mask editor for Text yet); a strength mixes the lettering back toward the main model's
  result. It does not make small lettering readable. We measured the character error rate of a
  recogniser (PaddleOCR's, a development tool that is not shipped) on 163 lines of lettering from
  19 CC0 photos, each enlarged 4× from a quarter of its size with JPEG 75 (the recogniser read the
  full-size lines at 2.9 %): plain bilinear resampling 19.4 %, bicubic 20.8 %, Lanczos 23.5 %,
  bicubic with sharpening 21.2 to 22.4 %, and the catalog's upscalers 23.3 % (RealWebPhoto DAT2),
  24.0 (HFA2k), 24.4 (Photo S), 25.4 (BHI DAT2, "lettering and buildings"), 27.0 (NomosWebPhoto), 27.5
  (Photo M), 28.9 (SPAN), 30.2 (HAT-S), 33.1 (SwinIR), 34.3 (Real-ESRGAN). Every upscaler
  redrew some letters ("which" became "wbich"), so the step carries no model and remakes the text by
  bicubic resampling, which is sharp enough to read and invents nothing. Lettering under about 10
  pixels high stays hard to read whatever is done (41 % of its characters wrong with bicubic, 45 to
  65 % with the upscalers). Detection on photos of 640 pixels along the long side missed about
  one line in ten (91 % found) and on 1280-pixel photos about one in forty (98 %). A photo with a side
  above 2500 pixels is also read at its own resolution, in overlapping 1920-pixel tiles, because the
  shrunk view loses small lettering: on four synthetic 6000 x 4000 and 8000 x 6000 photos the lines of 12 and 16 pixels cap
  height found went from 1 of 40 to 40 of 40, and those of 20 and 24 pixels from 21 of 40 to 40 of 40,
  at the cost of a few seconds of CPU time before the main model starts. Read at their own resolution, textures (gravel, sand, cloth) also look like large lines, so
  only the small, line-shaped boxes of the tiles count: on four text-free photos of 12 to 16 MP the area
  marked as text stayed under 0.5 % (it was 2 to 4 % on three of them when every tile box counted). Low light and Colour
  are not kept out of the mask: Low light left the recogniser's error rate on 863 characters of
  darkened photos at 1.4 %, against 1.6 % without it and 1.5 % with a plain gain, and when Colour
  runs as the main step Text keeps Colour's output hue while taking luminance from the photo. SeedVR2
  (video only) and Edit (a task of its own that rewrites the whole picture) cannot carry a text
  mask. The preview patch skips the step, because it sees too little of the photo to find the
  text.
- **Dehalo and Natural sharpen** run at the final output size after Text and Faces, for SDR only
  (refused when HDR is preserved on video, including mixed SDR/PQ clips). On video, Natural sharpen
  resets its noise average at scene cuts using a 32×32 luma thumbnail difference heuristic rather
  than container cut metadata. On 16-bit photos, luminance weights follow linear matrix ICC profiles;
  non-linear or LUT profiles fall back to Rec.709 weights.
- **Suggestions** (**Settings → Labs**, powered by `localsr_diagnosis_v2` hosted on
  `HerRei/localsr-app-models` `v1` in hybrid mode with analytical pixel/file-tag checks and the
  measured suggestion table in `desktop/src-tauri/resources/autopilot.json`) inspects one item at a
  time — photos, or videos when **Method** is set to **Per frame** — on **Quick** or **Best**
  (not offered for HDR files, inputs under 96 px on a side, Edit, custom checkpoints, Creative
  upscalers, or multi-selection). For photos it checks content type (`photo`, `illustration`,
  `film`), monochrome/halftone scan traits, recommended scale (`Same`, `2×`, `4×`), faces, noise,
  JPEG/compression blocking, blur, low light, edge halos, and text; for videos it also checks
  scan/telecine, brightness flicker, and camera shake, and suggests a complete multi-field recipe
  via **Suggest** (**Preview**, **Apply recipe** / **Use**, **Undo**, and optional **Run Suggest
  automatically on open**). Paint-based or large generative steps (**Dust & scratches**, **Remove
  objects**, **Reflections**) and **Colour** are not auto-ticked (black-and-white inputs only
  surface a colourisation note). Held-out synthetic noise reached Spearman 0.81 against gate 7.1's
  0.9 target (0.74 on texture scenes, 0.87 on others), while on PolyU real camera noise pairs the
  noise network reached AUROC 0.94 (0.943 overall; Canon 600D 0.88 lowest, others 0.93 to 1.00),
  clean synthetic pictures never received a `sure` noise finding (45/45), and the JPEG rules reached
  Spearman 0.92 against leave-one-out SSIM-Y (0.93 against recipe quality, 63/63 monotone steps).
  Fix suggestions only fire on calibrated `sure` findings (margin 0.02, crop IQR spread ≤ 0.05):
  on the fit split 53.7 % of clear or strong noise pictures are `sure` (1.2 % clean false, 0.6 %
  wrong) and on held-out synthetic 58 % (0 % clean false), while on the 100 real PolyU noisy shots
  8 read clear or strong and 0 of 8 are `sure` (53 none, 39 slight), so real camera noise rarely
  triggers a noise fix yet.
- **Target size (Exact output size)** resizes with Lanczos only (no model runs) when the target is
  under 5 % above the photo's size, and fits print sizes into the sheet without cropping. Format
  edge limits (WebP 16,383 px, JPEG 65,500 px, others 65,535 px), the 1 gigapixel cap and estimated
  save memory (above 70 % of RAM) are checked before inference.
- **SeedVR2 Light** (SeedVR2-3B Q4, Labs) is the smallest of the three SeedVR2 sizes and is for
  video only. It is a 2.0 GB download, against 3.4 GB for Compact (FP8). The catalog asks for 8 GB
  of graphics memory or a Mac with 16 GB; Compact asks for 12 GB or a Mac with 24 GB, and Full
  detail for 16 GB or a Mac with 16 GB. It runs on NVIDIA CUDA, AMD ROCm and Apple Metal, not on
  DirectML, Intel or OpenVINO devices. The three sizes share one VAE file, which is downloaded
  once. In our tests it gave the same result as Full detail, on one 5-frame 1080p clip; the speed
  and memory measurements are under Time and memory. Video jobs can still take hours, working
  memory depends on the output size, the clip length and offloading, and on AMD the first run at
  a new size compiles GPU kernels for several minutes. SDR output only, and no frame
  interpolation.

## Image editing

- Edit is experimental and tested only on the Mac. CUDA/ROCm packages also
  include editing support, but it has not been validated on those GPUs. Two
  configurations are validated at 512 px on the 16 GB M1 Pro: FLUX.2 klein 4B
  Q4_0 (about two minutes per edit with other apps open, without swapping) and
  Mage-Flow-Edit-Turbo Q6_K (about 96 s on the CPU backend because Metal
  produces blank white output for its diffusion transformer). Mage-Flow runs on
  the CPU on Windows and Linux too, with NVIDIA and AMD graphics: under Vulkan on
  an AMD RX 9060 XT its GPU output was a collage of faces and noise instead of the
  edited photo, and CUDA and ROCm have not been verified. It then needs system
  memory instead of graphics memory, and takes longer than a GPU edit (a 512 px edit took
  about a minute on a 24-core Intel Core Ultra 7 270K Plus). FLUX.2 klein Q8_0,
  the Qwen bundles and larger edit sizes have not run on real hardware yet; their
  memory profiles are estimates. Up to v0.1.5-beta the memory guard misread free
  memory on Macs and refused edits that fit.
- A 16 GB Mac uses FLUX.2 klein 4B or Mage-Flow-Edit-Turbo by default. Qwen Image Edit 2511
  Compact (Q2_K) is listed there too, with the note "Needs most of the memory": a
  512 px edit needs about 11 GB free with Quick and about 9.5 GB with Best, so it is refused
  while other apps hold the memory. The larger Qwen sizes need 24 GB or more.
  Quick (Lightning, 4 steps) is about nine times faster than Best (40 steps) and follows
  the instruction less reliably when it removes an object or replaces a background.
  Edits are limited to 512, 768 or 1024 px on the longest side, and the result is a
  new PNG. A batch edits its photos one after another and loads the model again for
  each one; its time is known before it starts only once two edits of every photo size
  in it were measured, so a folder of mixed shapes often shows no time until it runs.
  Photos cannot be added to a running Edit batch.
- The editing models are separate downloads of 5 to 26 GB. Qwen Image 2.1 is
  not offered for download because its license allows research and evaluation
  only, though you can supply your own local files for Qwen Image Edit 2511,
  Qwen Image 2.1, FLUX.2 klein, or Mage-Flow-Edit-Turbo under **Use your own edit model…**.

## Models

- No weights are bundled. Each model downloads from its author's release when
  you choose it, so the first use of a model needs a network connection. By
  default, models are stored in `LocalSR/models` (a portable copy keeps them in
  `LocalSR-Data/models`); you can move the model folder
  to another drive under **Settings → Storage** (engine and temporary work files stay
  in the app folder).
- Custom `.safetensors` checkpoints are accepted. Pickle-based `.pth`, `.pt` and
  `.ckpt` files can run code when loaded and are refused unless you tick
  *Allow this pickle-based checkpoint* in the app (on the command line, set
  `LOCALSR_ALLOW_UNVERIFIED_CHECKPOINTS=1`), only for files whose publisher you trust.

## Installation and updates

- Updates are downloaded and verified in the app on macOS, Windows and Linux.
  Settings, recipes and the queue are backed up before an update is installed.
- An AppImage replaces itself only when it runs as an AppImage from a folder you
  can write to; an AppImage under `/opt` owned by root has to be updated by hand.
- The Windows installer cannot roll back an update that fails halfway, for example
  on a full disk. Run the full installer from the website; settings, recipes, the
  queue and models are kept.
- Uninstalling the Store edition can delete its data folder, including settings
  and recipes. Back it up first; downloaded models live in the shared
  `LocalSR/models` folder and survive.
- An engine can wait for its signed file list (new in v0.7.0-beta). LocalSR checks an installed
  engine against a file list signed with the release key before it starts it, and an engine
  installed by an earlier version has no list yet. The Engine dialog shows such an engine as
  *Waiting for its file list*, and the status bar can say *Waiting for the engine's file list*.
  On an installed Windows edition with the NVIDIA (CUDA) engine, nothing runs meanwhile when the
  engine beside the app is not one this version's installer named (the case after an update from
  0.6): until the list is fetched (Check for Updates…, or Check again in the Engine dialog),
  imported (Import engine from file… with this version's engine package and its
  `.engine-files.json`) or this version's installer is run again with its engine parts beside it,
  jobs cannot start. When no engine of this version can start at all, the status bar says *No
  engine for this version*. On the other editions the engine that came with the app runs
  meanwhile, and the dialog says so.

### Portable copies (from v0.7.0-beta)

- A portable copy (the `-portable.zip` downloads, or any copy with the file
  `LocalSR-portable.txt` beside the app) never updates itself. It reports a new version
  and opens the download page: unpack the new zip, quit LocalSR, and move `LocalSR-Data`
  into the new folder.
- It does not start from a folder it cannot write to (a read-only stick or share, a CD,
  a zip opened in place): a message says so, and nothing is written. There is no
  "run without saving" mode: the engines live in the same `next` folder as the queue and
  the settings, so reading them from the read-only folder while writing elsewhere would
  need every engine path split from the profile.
- Model approvals of your own `.pth`, `.pt` and `.ckpt` files are asked again on another
  computer or account: their key stays with the account (the macOS Keychain, Windows
  DPAPI, the Linux keyring), never in the folder. On Linux without a keyring, approvals in
  a portable copy last until LocalSR quits. Approvals in the settings of a folder that
  someone hands you are always asked again.
- LocalSR's own files stay in the folder; the system and the graphics driver keep caches
  of their own. On macOS the window's web data stays in
  `~/Library/WebKit/com.localsr.desktop.next` (WKWebView's data folder cannot be moved;
  it holds only the welcome note's "seen" flag), macOS keeps its own preferences and
  window state for the app, and Core ML keeps compiled models in
  `~/Library/Caches/localsr-worker`. Windows' and the GPU drivers' shader caches stay
  where the system keeps them.
- macOS runs a downloaded app that was not moved in Finder from a random read-only place
  (App Translocation). LocalSR asks macOS where the original is and keeps its data beside
  that; if macOS cannot say, the copy runs as an ordinary one with its data in the
  account. The first start from Downloads can ask for access to the Downloads folder.
- Windows relies on the WebView2 runtime that Windows 10 and 11 include; a zip cannot
  install it as the installer does. Starting `LocalSR.exe` from inside the zip without
  unpacking it shows a message instead.
- One LocalSR runs at a time. On Windows and macOS a second start of another copy (a
  portable and an installed one, or two portable ones) brings the running one forward and
  opens nothing of the other. On Linux, where an AppImage runs from a new place each time,
  a portable copy has its own single-instance name, so it and an installed copy can run
  side by side, each with its own data.
- The Windows CUDA zip holds no engine (over GitHub's 2 GB per file): on its first start
  the window offers to download CUDA into `LocalSR-Data`, or DirectML when it
  detects only older NVIDIA cards. Settings > Performance > Engine > Change…
  also imports a compatible engine from the release files. The Linux zip is the
  CPU AppImage and can download a compatible CUDA or ROCm engine.
- A graphics engine you downloaded belongs to its version. After you move `LocalSR-Data`
  into a new version's zip, the copy keeps using it where the new version can run it and
  offers to download the engine of the new version (*Download* or *Not now*); an in-app
  update would have brought it along. Until you take it, an engine the new version cannot
  run leaves the copy on the engine in its zip (the processor's; none in the CUDA zip).
- A model folder or Save to folder you choose inside the portable folder is stored
  relative to `LocalSR-Data`, so it moves with the copy (another drive letter, another
  mount). A folder outside it, and an external FFmpeg or your own model files, are stored
  as full paths. When the Save to folder is not on this computer, results go to the
  Desktop until LocalSR quits and a message at start says so; the setting keeps your
  folder for a computer that has it, until you choose another one.
- A file over 4 GB cannot go on a FAT32 drive: such a model download is refused before it
  starts. Use exFAT or NTFS.

- Stopping an H.264 or HEVC export that uses an FFV1 master discards the unfinished output. The streamed macOS system encoder can keep a partial file.
