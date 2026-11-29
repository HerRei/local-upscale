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
| RealPLKSR Denoise | 1× | Fast photo denoising | 29.6 MB | CC BY 4.0 |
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
| DDColor (DDColor-L) | 1× | Photo colorization | 911.9 MB | Apache-2.0 |
| HAT-S Face | 4× | Face companion · verified import | 40.5 MB | Rights unresolved |
| HAT-L Face | 4× | Large face companion · verified import | 165.7 MB | Rights unresolved |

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

## Kandinsky ImageSR 2.0 · Labs

**Kandinsky ImageSR 2.0** by Kandinsky Lab is a one-step diffusion model for photos, chosen in
**Upscale** like an upscaler. One model enhances a photo at its own size (1×) or upscales it
2× and 4× (3× runs 4× and is resized when saved), and **Creativity** (0 to 8, 4 at first) says
how far it may move from the photo. It comes in two variants that share their FLUX.1-schnell
VAE: **Q8** (4.4 GB, Q8_0 weights) and **BF16** (8.1 GB, the release's weights). The
transformer is MIT, the VAE Apache-2.0. It works in fixed 1024-pixel output tiles, so it is
much slower than the other upscalers; see [Kandinsky ImageSR 2.0](kandinsky-imagesr.md) for
how LocalSR runs it, where it runs and what it was measured to take.

## Author credit and checkpoint terms

SPAN NomosUni, RealPLKSR Denoise, NomosWebPhoto, ESRGAN HFA2k and RealPLKSR HFA2k are models by
**Philip Hofmann (Phips / Phhofm)**. NomosWebPhoto, ESRGAN HFA2k and RealPLKSR HFA2k explicitly declare
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) on their
[NomosWebPhoto](https://huggingface.co/Phips/4xNomosWebPhoto_RealPLKSR),
[ESRGAN HFA2k](https://github.com/Phhofm/models/releases/tag/4xHFA2k) and
[RealPLKSR HFA2k](https://huggingface.co/Phips/4xHFA2k_ludvae_realplksr_dysample) pages.
The license permits sharing and commercial use with attribution and its other
conditions. LocalSR downloads the publisher's checkpoint files unchanged.

Stock HAT is by XPixel Group. The separate LocalSR face companions retain their
own [HAT-S Face](hat-s-face.md) and [HAT-L Face](hat-l-face.md) cards and selection
evidence. Their checkpoint rights remain unresolved: only an exact verified
copy that the user is independently permitted to use can be imported. A stock
HAT license does not clear the face-tuned weights.

See [model licenses](../model-licenses.md) for sources, provenance and restrictions
for the full catalog, including NAFNet, FBCNN, Real-ESRGAN and the YuNet face detector.
Application licensing does not replace a model author's terms.

## Video and Labs

The frame-by-frame engine uses compatible image upscalers. **SeedVR2 3B FP16 and
FP8** are separate, optional Labs downloads for supported engines. They export
SDR and can require substantial RAM, GPU memory and time. A smaller FP8 file does
not guarantee that a high-resolution clip fits in memory.

Optional frame interpolation uses **RIFE 4.26**, a separate approximately 25 MB
download, with the frame-by-frame engine. Its code and weights are MIT licensed;
see [model licenses](../model-licenses.md) for the source and checkpoint details.
It does not work with SeedVR2 or HDR preservation in this version.

Experimental HAT HDR preservation exports HLG/PQ, but these models were trained
on SDR. HDR quality remains unverified. For the exact codec, engine and feature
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
FLUX.2 klein 4B under Apache-2.0, and Mage-Flow-Edit-Turbo under MIT with a
Qwen3-VL-4B-Instruct Apache-2.0 encoder). See [image editing](../image-editing.md)
for memory profiles and [model licenses](../model-licenses.md#image-editing-models)
for provenance.
