# Models

LocalSR downloads models when you choose them. The catalog records the author,
source, license, exact file size and SHA-256; each checkpoint is verified before
loading. Restoration weights are not included in installers.

## Image catalog

| Model | Native scale | Use | Download | License |
| --- | --- | --- | ---: | --- |
| SPAN NomosUni | 4× | Quick photo upscaling | 4.5 MB | CC BY 4.0 |
| HAT-S | 4× | General photo upscaling | 81.1 MB | Apache-2.0 |
| HAT-L ImageNet | 4× | Larger general photo model | 165.8 MB | Apache-2.0 |
| RealPLKSR NomosWebPhoto | 4× | Degraded web photos | 29.7 MB | CC BY 4.0 |
| ESRGAN HFA2k | 4× | Best anime and illustration | 33.7 MB | CC BY 4.0 |
| RealPLKSR HFA2k | 4× | Anime video frames · Labs | 29.7 MB | CC BY 4.0 |
| Real-ESRGAN x2plus | 2× | Native 2× upscaling | 67.1 MB | BSD-3-Clause |
| RealPLKSR Denoise | 1× | Photo denoising | 29.6 MB | CC BY 4.0 |
| NAFNet SIDD | 1× | Camera-noise removal | 464.2 MB | MIT |
| NAFNet GoPro | 1× | Motion deblurring | 271.8 MB | MIT |
| FBCNN Color | 1× | JPEG artifact removal | 287.8 MB | Apache-2.0 |
| Real-ESRGAN x4plus | 4× | Classic real-world photo upscaling | 67.0 MB | BSD-3-Clause |
| Real-ESRGAN x4plus Anime 6B | 4× | Fast anime and illustration | 17.9 MB | BSD-3-Clause |
| SwinIR-M Real x4 GAN | 4× | Transformer real-world upscaling | 67.1 MB | Apache-2.0 |
| SCUNet Color (PSNR) | 1× | Blind real-photo denoising | 72.0 MB | Apache-2.0 |
| DAT2 BHI Real | 4× | Lettering, buildings and clean photos · very slow | 140.2 MB | CC BY 4.0 |
| DAT2 RealWebPhoto v4 | 4× | Noisy, compressed web and phone photos · very slow | 140.3 MB | CC BY 4.0 |
| BiRefNet | 1× | Developer-only background removal | 444.5 MB | MIT |
| MI-GAN | 1× | Fills wider marks in Dust & scratches | 28.1 MB | MIT |
| HVI-CIDNet | 1× | Brightens dark photos in Low light · Labs | 7.9 MB | MIT |
| TreeNet and TreeNet X-Trans | 1× | Cleans RAW sensor data before develop · Labs | 10.1 and 10.0 MB | MIT |
| WindowSeat (Q4, Q3, Q2) | 1× | Removes reflections in Reflections · Labs | 13.5, 10.2, 7.9 GB | Apache-2.0 |
| LocalSR Faces | 1× | Restores faces in Faces · Labs | 68.5 MB | PolyForm Shield 1.0.0 |
| DDColor (DDColor-L) | 1× | Photo colorization | 911.9 MB | Apache-2.0 |

The native scale is the model's trained output scale. A smaller requested output
(such as 2× or 3× on a 4× model) is resampled after inference. To keep the original
size, choose **Restore**. A 1× restoration model in **Restore** cleans an image
or video without enlarging it, and can also run under **Restore first** before an
upscaler. In Video **Restore** with no problem selected, only video and audio
options run.

For photos, **Quick** selects SPAN NomosUni and **Best** selects RealPLKSR
NomosWebPhoto. For illustrations, **Quick** selects Real-ESRGAN Anime 6B and
**Best** selects ESRGAN HFA2k, which preserves flat colours, white paper, QR codes
and fine line art. RealPLKSR HFA2k stays in the library; it can soften fine lines
and screentones, darken white paper and reduce colour saturation on some manga and
comic scans.
Photo models remain a choice in the library. HAT-S is
the smaller stock HAT option. No preset picks the two DAT2 models on its own: on an M1
Pro they take about ten times as long as Best (around 73 seconds per input megapixel;
on a CPU the gap is smaller), so choose them in the library, or pin one to Best, for
the photos they suit. Keep the tile size at 256 for them where memory allows: at 64 their
tile borders differ more from a whole-image run than Best's. Model choice
changes speed, memory use and visual results; compare a representative crop before
processing a large folder.

## Colour (DDColor)

Under **Restore first** (and **Restore** at 1×), the **Colour** option adds colour to
black-and-white photos using DDColor-L (911.9 MB). Colours are a guess. LocalSR converts the photo to Lab, runs
DDColor on the luminance channel of the photo resized to 512×512, resizes the predicted colour
channels back, and combines them with the original full-resolution luminance so
sharpness and fine detail stay intact. Already colourful photos still run with a
note in the job details. Videos use the same model on selected frames and carry colour
between frames, resetting at cuts. On DirectML, OpenVINO, and the Apple Neural Engine route, DDColor
runs on the CPU or PyTorch Apple GPU instead.

## Low light (HVI-CIDNet) · Labs

**Low light** brightens a photo taken in too little light, after Dust & scratches and before the
background is removed, the other fixes run and the photo is enlarged. It uses HVI-CIDNet
(Generalization weights, 7.9 MB, MIT), downloaded with the first start that uses it.

The model looks at the whole photo once, reduced to about 1.9 megapixels with the photo's own
shape (1600 × 1200 for a 4:3 photo, 1386 × 1386 for a square one; 1.3 megapixels on a device
with less memory for it, and once more at that size when the full one runs out of memory; a
smaller photo is used as it is). A guided filter then carries
the brightness and colour it found back to every pixel of the full-size photo, so the detail
comes from the photo itself and nothing is cut into tiles. The photo is smoothed very lightly
first, by an amount measured from its own grain, so brightening lifts less of the grain.

The strength goes from 0 to 1, 0.5 at first. In between, the brightening is taken back in light
rather than mixed with the photo: at 0.5 a night photo stays a night photo (mean brightness 46
to 99 of 255 on a candlelit street, 190 at 1); at 1 it looks lit by day. A photo that is already
bright changes little. Another strength does not run the model again. A strength of 0 leaves
the photo as it is.

The size, bit depth (16-bit photos stay 16-bit), colour profile, metadata and transparency of
the photo are kept; a black-and-white photo stays black and white. A 12 MP photo takes about
1.6 s on an M1 Pro (1.3 s with the lighter analysis) and about 7 s on its CPU. The model needs
about 6 GB of graphics memory, or 5 GB with the lighter analysis, which LocalSR uses when the
device has less than 7 GB for the step or the larger one runs out of memory. A Mac needs 16 GB of
memory. DirectML and OpenVINO devices run it on the CPU. The preview patch shows what the saved
photo gets at that place: it uses the analysis of the whole photo, kept while the photo is open,
so moving the square or changing the strength does not run the model again. Photos only.

## Kandinsky ImageSR 2.0, VOSR 2.0 and Recover · Labs

**Kandinsky ImageSR 2.0** by Kandinsky Lab is a one-step diffusion model for photos, chosen in
**Upscale** like an upscaler. One model enhances a photo at its own size (1×) or upscales it
2× and 4× (3× runs 4× and is resized when saved), and **Creativity** (0 to 8, 4 at first) says
how far it may move from the photo. All four variants share their Apache-2.0 FLUX.1-schnell VAE;
Q8, BF16 and Flash also offer an optional 9.8 MB MIT `TAEF1` fast preview decoder (preview patch
only; full exports use the original FLUX.1-schnell VAE): **Q8** (4.4 GB, 4B Q8_0 weights),
**BF16** (8.1 GB, 4B release weights), **INT8** on AMD ROCm (4.2 GB, 4B INT8 ConvRot), and
**Flash** (about 2.4 GB with the VAE, 2B whole-photo Q8_0 behind **Settings › Labs › Fast
generative upscaling (Flash)**). The transformers are MIT. The 4B variants work in fixed
1024-pixel output tiles, whereas Flash processes the whole photo in one step; see
[Kandinsky ImageSR 2.0](kandinsky-imagesr.md) for how LocalSR runs them, where they run and what
they were measured to take. None of them takes a text prompt.

**VOSR 2.0** (Labs) is an optional generative photo upscaler with automatic low-memory plans and
a tiled VAE default (including 8 GB and 16 GB Apple silicon Macs), and **Recover** (Labs, turned
on in Settings › Labs) restores heavily damaged single photos in one step with SeedVR2-3B Q4
(Apache-2.0) on 16 GB+ Macs or 6 GB+ CUDA/ROCm GPUs.

A photo can also be asked for an exact size, in pixels or as a print size at a PPI, instead of a
factor: the model runs at its own scale and the result is resized to the pixels. See
[Target size](target-size.md) for how that is done and the measurements behind it.

## Reflections (WindowSeat) · Labs

**Reflections** removes what a pane of glass reflects in a photo taken through it (a shop window,
a car window, a museum case, a picture frame), after Dust & scratches and before Low light, the
background, the other fixes and the enlargement. It uses WindowSeat by Zakarin, Wandel, Obukhov
and Dai (HUAWEI Bayer Lab), an Apache-2.0 add-on for Qwen-Image-Edit-2509 (Apache-2.0) that
LocalSR merged into the model and made three sizes of: Large (Q4, 13.5 GB with the files every
size needs), Medium (Q3, 10.2 GB) and Small (Q2, 7.9 GB). The chosen size downloads with the
first start that uses it. It has no prompt, no steps and no seed: the model removes the
reflection in one step, guided by the text embedding its authors trained with.

The photo is worked on in the authors' tiles: squares as large as its short edge (at least
768 px), at most four along each side and overlapping by 64 px or more, each shown to the model
at 768 × 768 and blended back with a triangular window. A photo whose short edge is under 768 px
is enlarged to it first. The step runs in the editing runtime that comes with LocalSR, one run
per tile, under the same memory guard as Edit, and needs a graphics card with 16 GB of memory
for Large, 12 GB for Medium and 8 GB for Small (where part of the model streams from system
memory). On a Mac, Small and Medium need 16 GB of memory (measured on a 16 GB M1 Pro: the runtime
streams the weights from the file, so a tile took the same time with a memory limit of 2.1 and
of 7.85 GB and LocalSR gives it 4.2 GB); Large is not offered on a Mac. The result keeps the photo's size, bit
depth, colour profile, metadata and transparency. Measured on a 16 GB RX 9060 XT: about 11 to 12
seconds per tile with every size; on a 16 GB M1 Pro about 2 minutes 40 seconds per tile, most of
it the VAE on the CPU.

Most photos take two tiles. The model sees each tile at 768 px (a 12 MP photo at about a quarter
of its size). LocalSR carries its result back to full size per pixel: where the model changed the
picture by less than 3 levels it takes the photo's own pixels minus the layer the model removed,
where it changed it by more than 8 the model's enlarged result, and a smooth mix between. Detail
outside the reflections is kept (on five test photos 77 to 101 percent of the original's fine
detail there, against 24 to 91 percent for the model's result alone); inside the areas where a
reflection was removed the model's 768 px result is used, so they can be softer (21 to 70 percent).
The brightness changes a little, by up to about 15 levels darker on those photos (mostly under 6). A photo of a reflection itself (a mirror, water) is left mostly as it is. Mac and Linux only for now; Windows follows when its
editing runtime has LocalSR's change. Photos only.

## Faces and other steps

These details came from [Known limitations](../../KNOWN_LIMITATIONS.md), which keeps only the
limits most people meet.

- **Unstable results.** NAFNet can produce unstable results on some scanned documents and, seen
  once, on a noisy photo; SPAN can on some periodic high-contrast patterns. LocalSR detects this.
  It first retries the failing region on a wider crop, then mirrored left-right, then turned 180
  degrees, and refuses to write the output, rather than saving a broken file, only when all of
  that also fails. Before the mirrored retry, two of eleven scans in the reproduction set were
  rejected.
- **Faces** (the step that restores each face with LocalSR's own face model; Labs) leaves a face
  alone when its eyes are closer than 20 px or when it is not among the 24 largest of a picture,
  and says so in the job's note. The detector (BlazeFace and the face mesh of Google's Face
  Landmarker bundle) also answers to a painted or animal face now and then, to hats and heavy
  occlusion by missing the face, and to faces turned more than about 60 degrees by giving poor
  alignment. HDR video is not given to the step. On a video the faces are tracked (found every
  sixth frame, followed in between, steadied and faded in and out); a face that leaves and returns
  starts a new fade. The face model changes who a face looks like less than a generative model
  does, but it can still alter a face on a bad source, which is why the strength can be turned
  down.
- **Remove background** (BiRefNet; Result > Backgr. row) is for photos only, in Upscale &
  restore. BiRefNet is a 444 MB download with the first start that removes a background. It finds
  one main subject and makes everything behind it transparent. It works the outline out at
  1024 × 1024 pixels whatever the photo's size, so single hairs and other very fine edges are not
  followed exactly; the outline is then enlarged with the picture. The subject is found after
  Dust & scratches, Reflections and Low light, and before the other fixes and the upscale.
  Transparency needs PNG, TIFF or WebP: a JPEG or HEIC choice is saved as PNG, and the Output line
  says so. On the Apple GPU it runs in FP16 with Auto precision (on an M1 Pro: the same matte to
  within 0.0002 mean alpha difference, 3.4 GiB held by the driver against 6.2 GiB in FP32, 14 %
  faster). A Mac with 8 GB gives LocalSR's GPU memory about 3.3 GiB (2.8 GiB with Safe memory
  mode), so there the pass sometimes does not fit; LocalSR then makes the matte on the CPU in FP32
  and says so in the job's notes. That takes about 12 s on an M1 Pro and about 6 GiB of memory.
- **Text** (in the Finish list; off at Same size and for resize-only targets) puts a photo's own
  lettering back into the result after the main model, so a model that redraws the picture cannot
  change it ("903-A" became "9035A" at Kandinsky's Creative). A small detector (PP-OCRv4, 4.7 MB,
  downloaded on first use before the main model starts, on the CPU) finds the lines; you can paint
  text it missed and take out what is not text; a strength mixes the lettering back toward the
  main model's result. The character error rate of a recogniser (PaddleOCR's, a development tool
  that is not shipped) on 163 lines of lettering from 19 CC0 photos, each enlarged 4× from a
  quarter of its size with JPEG 75 (the recogniser read the full-size lines at 2.9 %): plain
  bilinear resampling 19.4 %, bicubic 20.8 %, Lanczos 23.5 %, bicubic with sharpening 21.2 to
  22.4 %, and the catalog's upscalers 23.3 % (RealWebPhoto DAT2), 24.0 (HFA2k), 24.4 (Photo S),
  25.4 (BHI DAT2), 27.0 (NomosWebPhoto), 27.5 (Photo M), 28.9 (SPAN), 30.2 (HAT-S), 33.1 (SwinIR),
  34.3 (Real-ESRGAN). Every upscaler redrew some letters ("which" became "wbich"), so the step
  carries no model and remakes the text by bicubic resampling, which is sharp enough to read and
  invents nothing. Lettering under about 10 pixels high stays hard to read whatever is done (41 %
  of its characters wrong with bicubic, 45 to 65 % with the upscalers). Detection on photos of 640
  pixels along the long side found about nine lines in ten (91 %), on 1280-pixel photos about 39
  in 40 (98 %). A photo with a side above 2500 pixels is also read at its own resolution, in
  overlapping 1920-pixel tiles: on four synthetic 6000 × 4000 and 8000 × 6000 photos the lines of
  12 and 16 pixels cap height found went from 1 of 40 to 40 of 40, and those of 20 and 24 pixels
  from 21 of 40 to 40 of 40, at the cost of a few seconds of CPU time. Only the small, line-shaped
  boxes of the tiles count: on four text-free photos of 12 to 16 MP the area marked as text stayed
  under 0.5 %. Low light left the recogniser's error rate on 863 characters of darkened photos at
  1.4 %, against 1.6 % without it, and when Colour runs as the main step Text keeps Colour's hue
  while taking luminance from the photo. SeedVR2 (video only) and Edit cannot carry a text mask.
- **Suggestions** (Settings → Labs, `localsr_diagnosis_v2` with analytical pixel and file-tag
  checks and the measured suggestion table in `desktop/src-tauri/resources/autopilot.json`)
  inspects one item at a time, photos or videos with **Per frame**, on **Quick** or **Best** (not
  for HDR files, inputs under 96 px on a side, Edit, custom checkpoints, Creative upscalers or
  several items at once). For photos it checks content type, monochrome and halftone scans, the
  scale, faces, noise, compression blocking, blur, low light, edge halos and text; for videos also
  scan and telecine, brightness flicker and camera shake. Dust & scratches, Remove objects,
  Reflections and Colour are never ticked by it. Held-out synthetic noise reached Spearman 0.81
  against the 0.9 target (0.74 on texture scenes, 0.87 on others); on PolyU real camera noise pairs
  the noise network reached AUROC 0.94; clean synthetic pictures never received a `sure` noise
  finding (45/45); the JPEG rules reached Spearman 0.92 against leave-one-out SSIM-Y. Fix
  suggestions fire only on calibrated `sure` findings: on held-out synthetic noise 58 % are `sure`
  (0 % clean false), while of the 100 real PolyU noisy shots 8 read clear or strong and none of
  them `sure`, so real camera noise rarely gets a noise fix yet. That is why it stays Labs.
- **Preview on photo** skips the steps that act on the whole photo or change transparency (Text,
  Remove background) and says so on the chip; Generative fill shows in the result only.
- **Kandinsky ImageSR 2.0** with the Q8 weights used up to about 12 GB of a 16 GB Mac's memory, so
  other programs may be swapped out meanwhile. At 4× every Creativity, 0 included, drew whole faces
  from a few blurred pixels. Lettering too small to read turned into letter-like marks at 4 and 8.
- **Reflections.** Small misses part of strong reflections. A tile seam was seen once. A photo
  without a reflection still costs its tiles. WindowSeat was trained, according to its paper, on
  the authors' rendered scenes together with photos from COCO and academic reflection-removal
  datasets.

## Author credit and checkpoint terms

SPAN NomosUni, RealPLKSR Denoise, NomosWebPhoto, ESRGAN HFA2k and RealPLKSR HFA2k are models by
**Philip Hofmann (Phips / Phhofm)**. NomosWebPhoto, ESRGAN HFA2k and RealPLKSR HFA2k explicitly declare
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) on their
[NomosWebPhoto](https://huggingface.co/Phips/4xNomosWebPhoto_RealPLKSR),
[ESRGAN HFA2k](https://github.com/Phhofm/models/releases/tag/4xHFA2k) and
[RealPLKSR HFA2k](https://huggingface.co/Phips/4xHFA2k_ludvae_realplksr_dysample) pages.
The license permits sharing and commercial use with attribution and its other
conditions. LocalSR downloads the publisher's checkpoint files unchanged.

Stock HAT is by XPixel Group. The two face-tuned HAT companions (HAT-S Face, HAT-L Face) were
removed from the catalog in 0.7.0 because their checkpoint and training-data rights were never
verified. LocalSR no longer lists, downloads or pairs them; the Faces step uses LocalSR's own
face model (`localsr_faces_x1`, PolyForm Shield 1.0.0, trained on public-domain portraits and
Z-Image-Turbo synthetic faces; commercial rights in your own processed photos and videos are
unrestricted) instead.

See [model licenses](../model-licenses.md) for sources, provenance and restrictions
for the full catalog, including NAFNet, FBCNN, Real-ESRGAN and the face detector.
Application licensing does not replace a model author's terms.

## Video and Labs

The frame-by-frame engine uses compatible image upscalers. **SeedVR2 3B FP16, FP8 and
Q4** are separate, optional Labs downloads for supported engines (Q4 is the
smallest, 2.0 GB, and needs the least memory). They export SDR and can require
substantial RAM, GPU memory and time. A smaller file does not guarantee that a
high-resolution clip fits in memory. On AMD graphics cards (ROCm) the
first run at a new size compiles GPU kernels for several minutes (a photo took 673 seconds
the first time and 34 seconds after, on an RX 9060 XT); later runs are fast.

**SeedVR2 7B Q4 and 7B Sharp Q4** are the larger SeedVR2 model as 4.8 GB Q4_K_M
downloads. 7B Sharp is ByteDance's crisper checkpoint of the same 7B model; both
need the same memory. The figures are single measurements of a short test clip at a 1080p
target unless noted. On an AMD RX 9060 XT (16 GB) with the app's low-memory plan and a 29-frame
clip, 7B Q4 needed 5.8 GiB of graphics memory (an 8 GiB cap holds) and 11.3 GiB of system
memory (3B Q4: 5.6 and 7.1 GiB), and took 22.4 seconds per new frame (7B Sharp Q4: 22.7; 3B Q4:
22.1), so on that card the larger model costs memory, not time. On a 16 GB Apple M1 Pro, with a
13-frame clip of 480 × 270 pixels, both 7B sizes ran out of memory at 1080p. At 1280 × 720 they
finished at about 51 seconds per new frame (3B Q4: 43 seconds), with a peak of 7.4 GiB and heavy
swapping, and at 1600 × 900 the 7B took about 77 seconds per new frame with a peak of 9.3 GiB,
also swapping heavily. The 3B Q4 at 1080p took about 93 seconds per new frame on that Mac
(6.6 to 7.2 GiB; about 59 seconds per frame in an earlier 5-frame clip). The AMD seconds per frame
are not the Mac's: different device and clip. LocalSR lists 24 GB as the smallest Mac for the 7B
sizes. In an earlier run on the RX 9060 XT with the low-memory plan, Full detail needed 15.4 GiB
and FP8 9.1 GiB of system memory at the same graphics memory as the 3B Q4.

Looking at 100 % crops of three frames (the 4th, 14th and 24th) of the 29-frame clip, input next
to 3B, 7B and 7B Sharp: on this clip the 7B and the 3B look nearly the same, and 7B Sharp has
slightly crisper edges. That is one clip and a small difference; the 7B sizes cost more download
and memory, and on this clip bought little.

Optional frame interpolation uses **RIFE 4.26**, a separate approximately 25 MB
download, with the frame-by-frame engine. Its code and weights are MIT licensed;
see [model licenses](../model-licenses.md) for the source and checkpoint details.
It does not work with SeedVR2 or HDR preservation in this version.

Experimental HAT HDR preservation exports HLG/PQ, but these models were trained
on SDR, so judge HDR results by eye. For the exact codec, engine and feature
boundaries, read [video support](../video-support.md).

## Your own models

Supported `.safetensors` checkpoints can be imported. Unverified pickle or
TorchScript files are blocked by default. For files whose publisher you trust,
tick **Allow this pickle-based checkpoint** in the app. Approval is remembered by SHA-256,
so a changed file needs approval again. LocalSR honours only approvals given in the app:
each one is sealed with a key the system keeps for LocalSR (the Keychain on macOS, Windows
data protection, the desktop keyring or a private file on Linux), and an approval without
a valid seal is asked again; approvals given before 0.7.0 are sealed once at its first
start. A queued job that names an own checkpoint runs only while its approval holds.
A compatible up-to-date engine is required for
pickle-based checkpoints. Safetensors files need no tick. Your checkpoints
appear in **Your own file** in the model library, where you can rename and select them.
On the command line, set
`LOCALSR_ALLOW_UNVERIFIED_CHECKPOINTS=1`. Check your model's license, architecture,
scale and colour assumptions before using it.

Own checkpoints can use any architecture that Spandrel 0.4.2 loads (ESRGAN, SPAN,
RealPLKSR, SwinIR, HAT, DAT, SCUNet, NAFNet and many more), plus **NERVE** and
**HEART** (#154), whose loaders LocalSR includes itself because Spandrel 0.4.2 does
not yet ship them. Both support FP16; on a Mac they run through PyTorch on the Apple
GPU rather than the Neural Engine, and on an Intel NPU they run on the CPU. On
DirectML and OpenVINO GPUs they go through the same ONNX export and first-tile
check as other architectures.
If a checkpoint cannot be recognized, LocalSR reports when its keys suggest a
MoSR or MoESR model that this version cannot load. Other unrecognized models
show a general unsupported architecture message.

## Image editing

Prompt-based editing downloads optional multi-file bundles from
`src/localsr/core/edit_catalog.json` (Qwen Image Edit 2511 under Apache-2.0,
FLUX.2 klein 4B under Apache-2.0 — including an optional outpaint LoRA for **Expand** in Labs and
a 512 px CPU path on GPU-less 16 GB+ x86-64 PCs — Kandinsky 5.0 I2I Lite INT8 in Labs, and
Mage-Flow-Edit-Turbo in Labs under MIT with a Qwen3-VL-4B-Instruct Apache-2.0 encoder and
Microsoft's research-only disclosure). See [image editing](../image-editing.md)
for memory profiles and [model licenses](../model-licenses.md#image-editing-models)
for provenance.
