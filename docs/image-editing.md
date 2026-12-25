# Image editing

**Edit** is a task in the Enhance pane, beside Upscale and Restore. Select an
image, choose Edit, write what should change, and press **Edit selected**. The
result is a new PNG in the output folder; the original stays intact. Progress,
cancellation and the before/after preview use the same queue as every other job.
With several photos in the Inputs list the status bar offers **Only this one** and
**Edit all 12**: the whole list is the batch, and LocalSR queues one edit per photo in
list order, each with the same instruction, model, Quality, steps, edit size and seed
(the number in the Seed field), so a photo comes out as **Only this one** would edit it.
Videos in the list are left out. The edits run one after another; each loads the model,
runs and releases it, and the engine checks the free memory before every one. A photo
that fails does not stop the others; **Last error** shows why. **Cancel queue** stops the
running edit and drops the waiting ones; finished edits stay. After a stop or a failure,
**Edit the other 7** edits only the photos of that batch that have no result yet, as long
as the instruction, the settings and the list are unchanged (in this session only). The
cost line reads "about 28 min for 12 edits" once this computer has measured two edits of
every photo size in the batch.

Use **Paint mask…** below the instruction when only part of a photo should change. It
opens the **Edit: area** brush bar in the preview pane (paint, erase, **Invert**, `B`/`E`/`[`/`]`
shortcuts, and holding `M` to hide paint), and typing in the instruction box works while
the bar stays open. When a photo has a painted mask, LocalSR edits a padded window around
the mask at the chosen **Edit size**, blends a soft edge, keeps every unpainted pixel
identical to the original, and saves the result at the photo's original pixel dimensions
regardless of **Edit size**; if the painted bounds are much wider than **Edit size** (more
than 1.5×), a note warns that the edit inside the mask will be softer. Hovering or focusing
**Painted area** highlights the mask in the preview, and the clear button beside it removes
the mask so the edit covers the whole photo again. In a batch, each photo keeps its own
mask and photos without paint are edited whole.

Use **+ Reference** (or drop photos onto the prompt box) to attach extra reference images
that the edit can draw from—such as a sky, clothing, an object or a colour mood. The photo
being edited is numbered **image 1** and attached references follow in order as **image 2**
and up; name them that way in the prompt, or start from the **Reference** category in
**Examples**. Each model sets how many references it takes: **Qwen Image Edit 2511**
(including Small and Lightning) takes up to 2, **FLUX.2 klein 4B** takes up to 3, and
**Mage-Flow-Edit-Turbo**, **FLUX.3 Image Klein** and custom models take none (0). Switching
to a model with a lower limit keeps the extra tiles marked with a note and a button to remove
the extras. References stay for the current session only, apply to every photo in a batch, and
when combined with a painted mask the cropped mask window is passed as image 1 while references
are passed whole.

`Recipes ▾ › Save current as recipe…` saves an Edit as a recipe: the instruction, the
exact edit model, Quality (when the model offers it), Steps, the edit size and the seed.
The Expert settings, Save to and the hardware are not saved. Applying an Edit recipe
switches to Edit and replaces the instruction (⌘Z or Ctrl+Z in the field brings the old
text back); it starts nothing. A recipe whose model the catalog no longer lists sets the
instruction and the values and keeps the chosen model.

The model row under **Model** shows the chosen editing bundle and its size
variant; when the bundle is not on this computer yet, the start button names the
download ("Download 5.3 GB, then edit"). **Change…** opens the model library on
the **Edit with a prompt** group, which groups the bundles by model family and
lists the sizes that fit this computer, with the memory each needs and the
largest edit size it starts with. Heavier sizes stay behind **Show … more that
need more memory than this computer has**.
**Advanced** has **Automatic** and fixed 512, 768 and 1024 px choices.
The worker checks free memory before the app offers a model or size. Automatic starts at
the machine's size ceiling and steps down within the selected model as needed. A fixed
size stays selected if memory gets tight, and the app shows a fitting size or model when
available. **Use recommended** returns to automatic selection.

A Mac prefers models whose 512 px peak uses at most 35% of installed unified memory,
including Lightning when Quick is active. Qwen Q2_K is excluded from that preference.
On dedicated cards, the app prefers FLUX.2 klein below 10 GB and the largest admitted
Qwen variant from 10 GB. Qwen Small remains a manual alternative. On Windows and Linux
x86-64 PCs without an editing GPU (CPU-only builds, DirectML, Intel graphics or a card
below the GPU editing minimums), FLUX.2 klein 4B runs at 512 px on the CPU when free
system RAM meets its CPU requirement (about 9 GB free for Q4_0, fitting ~16 GB+ PCs,
and 32 GB+ PCs for Q8_0). Mage-Flow-Edit-Turbo (Labs) is never chosen automatically on
any PC or Mac: when it is chosen in the Model library after turning it on in Labs, it
runs on the CPU when its free system RAM check passes, including when the selected
accelerator is DirectML, Intel or a Snapdragon NPU. The selected accelerator setting
stays saved. When nothing is chosen and no default model fits on the computer (an Intel
Mac, which ships no editing runtime, or a PC below FLUX.2 klein 4B's CPU RAM floor),
Edit says "No default editing model runs on this computer. Use Upscale & restore."

Settings › Labs also offers two optional Edit modes: **Expand** (outpainting a single
photo by up to half its width or height per side with FLUX.2 klein 4B and a 76 MB
outpaint LoRA while keeping the original interior pixels byte-exact and marking the file
as an AI composite) and **Kandinsky 5.0 I2I Lite (INT8)** for prompt editing on
supported GPUs. The Windows AMD ROCm Labs edition runs GPU edits through upstream
stable-diffusion.cpp's Vulkan build (`sd-cli.exe`).

**Expert** is a card under **Run at low priority**. Closed, it lists the settings that differ
from automatic; open, it holds **Text encoder** and **VAE** (**Automatic · GPU · CPU** each;
Mage-Flow-Edit-Turbo shows **CPU** and "Runs on the CPU"), **GPU memory**, **Allow any edit
size**, **Allow models larger than the GPU** and **Reset to automatic**. A model that only that
last tick lets through says **Larger than this GPU** on its model line and in the model library.
Each memory reason is said once: lasting ones on the model line and in the edit size's ending,
and what is short right now (in whole GB) in one note above the start button.

While an edit runs, the canvas and the status bar name its phase (checking the
model files, loading, reading the photo, reading your instruction, the sampling
steps, finishing the image in parts, saving) with an overall percentage. Phases
without a counter of their own advance with time so the bar never stands still.

The catalog contains three families: Qwen Image Edit 2511 in seven GGUF sizes (the six
Unsloth quantizations and LocalSR's own Small, below),
FLUX.2 klein 4B in two sizes, and Mage-Flow-Edit-Turbo in Q6_K. FLUX.2 klein
is Black Forest Labs' distilled four-step editor (Apache-2.0, with a Qwen3-4B text
encoder and the FLUX.2 autoencoder); it is the default family on 16–36 GB Macs with Quick
(16–32 GB with Best), where Qwen Image Edit 2511 needs more than 35% of unified memory.
Mage-Flow-Edit-Turbo is a four-step, 4B editor (MIT via Comfy-Org's repack and
johnsor's Q6_K GGUF, with Qwen3-VL-4B-Instruct under Apache-2.0 for text and
reference vision); it runs on the CPU on every computer. It is a Labs model and never chosen
automatically (Microsoft released it for research only, and LocalSR runs it without Microsoft's
own content filter; [model licences](model-licenses.md)). FLUX.3 Image
Klein (5.6B, 16-step distilled editor, Qwen3-VL-4B-Instruct text encoder and FLUX.2
autoencoder) is offered as an opt-in family under FLUX Kommunity License v1.0
(`terms_acceptance_required: true`, never chosen automatically as a default). The
bundled native runtime is stable-diffusion.cpp revision
`f036d778c08c8dc7173adda072848cd89f22e47f`. Qwen and Mage-Flow bundles have four components
(diffusion transformer, text encoder, vision projection, VAE); FLUX.2 klein and
FLUX.3 Image Klein bundles have three, since they condition on the encoded reference
image instead of a vision projector. Every component has a pinned upstream revision, exact byte size and
SHA-256 digest.
Downloads resume through LocalSR's existing downloader and are verified before
installation and again before inference. Components are shared within each model
family, so changing quantization does not redownload a matching encoder or VAE.

## Qwen Image Edit 2511 Small

Small is a second, smaller size of Qwen Image Edit 2511 beside Q2_K, which stays the starting 2-bit
Qwen size everywhere (`qwen_edit_2511_small`, quantization label `Q2_K mix`,
shown as **Small** in the library). It is LocalSR's own file, `qwen16-M-imat.gguf` (6,861,712,576
bytes, SHA-256 `137c641553f851362b23871680a339540df287fe44f86321c275056058273fba`): the Unsloth
Q8_0 GGUF of Qwen-Image-Edit-2511 (Qwen, Apache-2.0; revision
`52838251db242ddd8e8d0118de36c71006d7c397`) quantised by LocalSR with `sd-cli -M convert`
into a Q2_K mix (lower-bit i-quant types in the middle blocks, K-quants at the edges, BF16 for
the embeddings and output layers) with an importance matrix collected on calibration photos.
Same picture quality as Q2_K in a blind comparison and in metrics, and about 0.5 GiB less
memory at its peak. Its speed per step may differ from Q2_K's; no figure is claimed here.

It shares the text encoder, vision projector and VAE with Q2_K, which are the same catalog
entries and one set of files in the family's folder, so installing Small beside Q2_K downloads
only its 6.9 GB file and Quick uses the same Lightning add-on. The catalog marks it
`alternative_to: qwen_edit_2511_q2_k` (and `variant_name: Small`): the window never starts with
it (`recommendAnyEditModel`), and when an edit starts with Q2_K while the free memory is too low
for Q2_K but enough for Small (on a 16 GB Mac, between about 8.9 and 9.5 GiB free for Best),
the refusal adds that Small would fit, how much it needs and whether it is already downloaded,
and asks to pick it under **Change…**. Where Q2_K is admitted, or Small would not be either, the
message is unchanged. Beside a dedicated GPU admission does not depend on the transformer's size
once the card holds its tier, so there is no such gap there.

The file is hosted in the `qwen-image-edit-2511/` folder of
[HerRei/localsr-models](https://huggingface.co/HerRei/localsr-models/tree/ca81970eeeff526414a127e1c9be4668ee9c9237/qwen-image-edit-2511)
as a single unsplit GGUF file (Hugging Face has no per-file size limit) alongside its Apache-2.0
`LICENSE` and `NOTICE.md`, pinned at revision `ca81970eeeff526414a127e1c9be4668ee9c9237`
(`QWEN_SMALL_REVISION` in `scripts/refresh_edit_catalog.py`).

## Lightning (4 steps) for Qwen Image Edit 2511

The catalog also lists one speed add-on: LightX2V's Qwen-Image-Edit-2511-Lightning 4-step
LoRA (`Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors`, 849,608,296 bytes,
Apache-2.0, pinned at Hugging Face revision `107d238d68b8387e32843d0b4a2e24ceb0d3ad86`). It is
an entry of `src/localsr/core/edit_catalog.json` with `kind: "speed_addon"` and
`speed: "lightning"`, never an edit model of its own: the engine's `edit_catalog()` and the
desktop's model lists leave it out, and the desktop lists it apart, with its install state.
It is downloaded, verified, moved with the model folder and removed like an editing bundle,
into the family's folder; one file serves every Qwen Image Edit 2511 size.

An edit request chooses its speed per job: `speed` is `full` (the default, and what a request
without the field means) or `lightning`. A Lightning edit applies the LoRA at run time
(`--lora-model-dir` with the file's folder, `--lora-apply-mode auto`, its full file name as
the prompt's `<lora:…:1>` tag), with guidance 1 and 4 steps. A step count from the request,
the model's own 40 or one set under Advanced, does not apply to it; the job log says so. The
desktop sends Lightning only to an engine that lists the `edit_lightning` feature, and only
with the add-on installed: it resolves the file from the catalog entry in the current model
folder when the edit is queued and again when it is sent, as it does the editing runtime, so a
queued Lightning edit whose file was removed fails before anything is sent. The engine checks
the file's name, size and SHA-256 like a bundle component, and refuses a runtime whose
`--help` does not list the LoRA options. Without a saved choice the desktop plans Lightning,
unless the Qwen model is installed and the add-on is not; the plan then counts the add-on's
download with the model's.

The runtime would load any `<lora:NAME:WEIGHT>` tag in a prompt, from the LoRA folder or from
an absolute path. Every edit, Lightning or not, removes such tags and unclosed tag starts
from the instruction first, and the job log notes it.

## Capacity profiles

These are starting profiles, **not measured fit guarantees**. GiB means 1024³
bytes. Available RAM, free VRAM, image dimensions and other apps decide whether a
job is admitted. The native process memory-maps the quantized weights and touches
them lazily, so only one phase is resident at a time: the text encoder and vision
projector while the prompt and reference are encoded, the transformer while the
image is sampled. It may segment GPU execution and never converts a GGUF model to
FP16/BF16 as a loading fallback.

`scripts/refresh_edit_catalog.py` derives the tiers from that phase model and
writes the JSON catalog used by the worker's admission check. Update this table
when regenerating the catalog. A bundle with a measured peak (Qwen Image Edit 2511 Q2_K)
uses that peak instead of the phase model and the worker's own Mac reserve, and must fit
with its Lightning add-on as well.

The catalog also carries what the engine asks for on a Mac, so the window never works it out
again: `peak_unified_bytes` (a 512 px edit without the reserve for other apps),
`peak_unified_quick_bytes` (with the Lightning add-on) and, on a Reflections size measured on a
Mac, the memory budget one tile runs with (`dereflect.unified_required`; 4.2 GiB for Small and
Medium: sd-cli's footprint follows the `--max-vram` the engine passes, and a tile took the same
time at budgets of 2.1 to 7.85 GiB on a 16 GB M1 Pro). The window's fit labels
(`editFitFor`) and the default model (`recommendAnyEditModel`) read them. After changing
`edit_memory` or `dereflect.UNIFIED_PEAKS` run
`PYTHONPATH=src .venv/bin/python scripts/refresh_edit_catalog.py --memory`, which rewrites the
catalog's memory numbers and `tests/fixtures/edit_memory_cases.json`; `tests/test_edit_memory_parity.py`
fails until it has been run, and the Rust (`editing.rs`) and TypeScript
(`editMemoryParity.test.ts`) tests read the same cases. The tiers:

- **Mac (unified memory):** the smallest Apple memory size where the heaviest
  phase plus the reserve fits in about 70% of memory (what an idle Mac has free),
  and the transformer with its working buffers stays under 60% of memory, below
  Apple's recommended Metal working set.
- **Dedicated GPU:** the smallest card whose memory holds the transformer with
  the usual driver overhead (87% of the nominal size). The encoders run from
  system RAM, and an 8 GB card still needs enough host RAM for them.

| Family | Size | Bundle | Transformer | Mac unified memory | GPU memory |
| --- | --- | ---: | ---: | ---: | ---: |
| Qwen Image Edit 2511 | Q2_K | 10.8 GiB | 7.0 GiB | 16 GiB (measured) | 8 GiB |
| Qwen Image Edit 2511 | Small (Q2_K mix) | 10.2 GiB | 6.4 GiB | 16 GiB (measured) | 8 GiB |
| Qwen Image Edit 2511 | Q3_K_S | 14.0 GiB | 8.6 GiB | 24 GiB | 12 GiB |
| Qwen Image Edit 2511 | Q4_K_M | 17.7 GiB | 12.3 GiB | 32 GiB | 16 GiB |
| Qwen Image Edit 2511 | Q5_K_M | 19.4 GiB | 14.0 GiB | 32 GiB | 20 GiB |
| Qwen Image Edit 2511 | Q6_K | 21.1 GiB | 15.7 GiB | 36 GiB | 20 GiB |
| Qwen Image Edit 2511 | Q8_0 | 25.7 GiB | 20.3 GiB | 48 GiB | 24 GiB |
| FLUX.2 klein 4B | Q4_0 | 4.9 GiB | 2.3 GiB | 16 GiB | 8 GiB |
| FLUX.2 klein 4B | Q8_0 | 8.3 GiB | 4.0 GiB | 16 GiB | 8 GiB |
| Mage-Flow-Edit-Turbo | Q6_K | 6.2 GiB | 3.2 GiB | 16 GiB | 8 GiB |

Automatic Edit starts at 512 px on discrete GPUs. On Macs it starts at 512 px below
36 GB, 768 px from 36 GB, and 1024 px from 48 GB. On PCs, CPU-only Mage-Flow starts
at the largest size whose estimate and reserve fit within two thirds of installed RAM.
The worker checks the current free memory at that size and can step down automatically.
A typical 16 GB CPU-only PC uses Mage-Flow at 512 px. A 32 GB machine can use 1024 px
with enough free RAM. Edit leaves at least 4 GB or 10% of installed system RAM on PCs,
and at least 2 GB or 10% of unified memory on Macs, whichever is greater. When no
editor fits, the app leaves Edit unselected and keeps Fix available.

Each model carries its own step count (40 for the Qwen editors, 4 for FLUX.2
klein and Mage-Flow-Edit-Turbo) and guidance; **Steps** under Advanced overrides it for the chosen model
only. Dimensions are aligned to 32 pixels and the source is resized to the chosen
longest edge. Qwen Image 2.1 is not offered for download: its Qwen Research License allows
research and evaluation only. The backend still supports bundles that require
explicit license acceptance (a checkbox in the library before the download, and
again under the model row before an edit starts) should one be added. Lower quantizations can reduce edit fidelity; CPU offload also makes
small-GPU edits slower. No timing or quality guarantee is attached to these
starting profiles.

### Your own edit model

At the end of the **Edit with a prompt** list in the model library, **Use your own
edit model…** lets you pick local model files without copying or downloading
anything. Choose a family supported by the bundled `stable-diffusion.cpp`
runtime (Qwen Image Edit 2511, Qwen Image 2.1, FLUX.2 klein, or Mage-Flow-Edit-Turbo; GGUF diffusion
headers are detected when available) and pick the component files it uses
(diffusion model, text encoder, vision projector for Qwen and Mage-Flow families, and VAE).
Steps and guidance scale default per family (40 steps and CFG 2.5 for Qwen
Image Edit 2511, 40 steps and CFG 6.0 for Qwen Image 2.1, and 4 steps and CFG
1.0 for FLUX.2 klein and Mage-Flow-Edit-Turbo). Before saving, LocalSR runs a quick metadata check with
`sd-cli` and refuses incompatible or unreadable files. The memory guard
estimates peak memory from the real sizes of your files on disk, and custom
paths and file names are omitted from diagnostic summaries and redacted from
crash reports. You remain responsible for the licence of any model files you
supply. If a custom edit model uses a downloaded component, LocalSR updates that
component's path when you move the model folder. Other custom files stay where
you put them.

## Memory and lifecycle

- A queued edit runs the editing runtime LocalSR resolves when the edit starts: one
  chosen in LocalSR's file dialog since it started, otherwise the one that comes with its
  engine. Without either, the edit fails.
- Cached restoration models are released before an edit is admitted; the queue runs
  one inference job at a time.
- Free host memory is checked before any runtime starts, after bundle
  verification, and again in the guard immediately before the native process starts.
  On a Mac "free" is the system's own free level (`kern.memorystatus_level`, the
  figure `memory_pressure` prints), which counts file cache and compressible memory
  macOS hands out without pressure; elsewhere it is the available RAM the OS reports.
  psutil's macOS figure (free plus inactive pages) reads about 5.5 GiB on a busy
  16 GB Mac that macOS itself reports as 70% free.
- Host memory reserve: on a Mac the larger of 2 GiB or 10% of physical RAM, beside
  a dedicated GPU the larger of 4 GiB or 10%. The estimate
  is the heaviest phase with 10% headroom: the encoders, or the transformer (on
  unified memory) with the VAE and a working set for activations (1.5 GiB on
  unified memory, 1 GiB beside a dedicated GPU, scaled with the edit size). The
  supervisor's process limit allows every mapped file to stay resident, which is
  normal when memory is plentiful.
- The Lightning LoRA counts only in a Lightning edit. On unified memory it samples with
  the transformer at 2.14 times its file size (its weights and the buffers that apply it);
  beside a dedicated GPU the card holds its weights with the transformer, so it counts
  against the GPU budget and the edit size, not host memory.
- Qwen Image Edit 2511 Q2_K on unified memory uses its measured peaks plus 2%: 7.31 GiB at
  40 steps and 9.00 GiB with Lightning (16 GB M1 Pro, 512 px, 28 November 2026), so a
  512 px edit needs about 7.5 GiB plus the reserve, or 9.2 GiB with Lightning: about 11.2 GiB
  free on a 16 GB Mac. A larger edit on a bigger Mac adds its larger working buffers.
- Qwen Image Edit 2511 Small uses its own measured peak, 6.76 GiB at 2 steps without the
  LoRA (Q2_K in the same sitting: 7.21-7.29 GiB), plus 2%; its Quick peak, 8.7 GiB, is derived
  from Q2_K's with the LoRA less what Small saves, not run.
- Dedicated VRAM reserve: the larger of 2 GiB or 15% of capacity; the native
  budget is capped at 80% of capacity and at current free VRAM minus the reserve.
  Metal uses at most 60% of physical unified memory as the native managed budget.
- CPU offload, mapped weights, disabled prefetch, two CPU threads, Flash
  Attention and tiled VAE encoding/decoding are enabled. Edit 2511 explicitly enables
  `qwen_image_zero_cond_t=true`, as required by the runtime's model documentation.
  Mage-Flow-Edit-Turbo runs on the CPU backend (`--backend cpu` with default
  physical-core threading) on every computer: the pinned Metal backend produces
  all-white output for its diffusion transformer, the Vulkan backend produced a
  collage of noise on an AMD RX 9060 XT, and CUDA and ROCm are unverified. The
  catalog marks the bundle `cpu_only` (also an own-files Mage-Flow bundle), the
  text encoder and VAE placement settings do not apply, and admission beside a
  dedicated GPU counts every part, the transformer included, in system memory
  and none in VRAM.
- A small supervisor checks free memory, pressure, swap growth and the native
  process's memory every 250 ms and names the reason when it stops an edit. On a
  Mac, compressing memory and some swapping are how macOS makes room, and
  "warning" pressure is routine while a model loads, so the edit stops only on
  critical pressure (two samples in a row), when swap grows by more than the larger
  of 4 GiB and half of physical memory (8 GiB on a 16 GB Mac), when swap is growing
  while the system volume has less free space than the disk reserve (8 GB; swap
  lives there), when warning pressure has lasted 90 s and swap grew by more than
  2 GiB within that time, or when the process outgrows its limit. Beside a
  dedicated GPU it stops when available host memory falls below the reserve, when
  Linux reports that every running task waited for memory at least 20% of the time
  (PSI `full avg10` in `/proc/pressure/memory`) for 10 s, when more than 512 MiB went
  to disk swap while available memory stayed under twice the reserve, or when the
  process outgrows its limit. Swap alone does not stop it: Linux moves cold pages to
  swap long before memory runs short, and swap on zram (`/dev/zram*` in `/proc/swaps`)
  is compressed RAM that available memory already accounts for. On a Linux PC with
  8 GB of zram, 0.5 GiB of swap while 18 GiB was available used to stop Qwen Image
  Edit 2511 at 512 px; a rerun of the same edit finished in 27 s. On Windows swap is
  the page file, and there is no PSI. The job's error names the reason (for example
  `Editing stopped to protect system memory: only 3.0 GiB of memory was left.`).
  On a Mac the process is measured by its physical footprint, since the
  memory-mapped weights are clean pages the system can drop; elsewhere by RSS. The
  kernel figures are read in-process (`sysctlbyname`, `/proc`), never by spawning
  `sysctl`.
- Measured on the 16 GB M1 Pro with other apps open (8 October 2026): FLUX.2 klein
  4B Q4_0 at 512 × 352 px took about 130 s, peaked at a 2.6 GiB footprint (6.4 GiB
  RSS including mapped weights), kept pressure normal and did not swap; the free
  level fell from 71% to 40%.
- Measured on the 16 GB M1 Pro (28 November 2026): Qwen Image Edit 2511 Q2_K at 512 px
  took 20.6 min at 40 steps (7.31 GiB peak footprint) and about 2.3 min with Lightning
  (8.97-9.00 GiB); on a 16 GB graphics card Q4_K_M at 512 px took 161 s at 40 steps and
  24 s with Lightning (means of 15 edits each).
- Measured on the 16 GB M1 Pro (22 November 2026): Mage-Flow-Edit-Turbo Q6_K at
  512 × 288 px on CPU with the app's flags (`--backend cpu`, mapped weights) took
  95.9 s and peaked at a 0.44 GiB physical footprint (2.8 GiB RSS).
  Its stdin pipe also detects cancellation, worker restart or worker death.
- Native weights live only in the disposable process. On success, cancellation,
  pressure failure or runtime error the process is reaped and temporary files are
  removed. A verified output is published without overwriting an existing file.

These checks reduce risk; a user-space watchdog cannot provide an absolute OS-level
guarantee against sudden allocations by unrelated applications. The native VRAM
budget covers managed weights/runner buffers, not every allocation made by a driver.
The implementation never raises macOS working-set limits or probes fit by allocating
models until the system runs out of memory.

## Packaging and development

`scripts/build_tauri_preview.py` prepares the editing runtime automatically and
`packaging/tauri_worker.spec` includes it with the engine. Models remain optional
downloads. Apple Silicon uses a pinned source build with Metal. The Windows
editions use upstream's SHA-256-pinned prebuilt archives (the CPU archive for the
CPU and DirectML editions; the CUDA 12 archive and its CUDA runtime archive for the
CUDA edition), with the archives' licence files kept beside them. Linux editions
build the pinned source with LocalSR's patch: a CPU runtime for the CPU and XPU
editions and a Vulkan runtime for the CUDA and ROCm editions, which needs a
working Vulkan driver on the selected GPU. GPU editing runs on Apple silicon and
on CUDA or ROCm graphics cards that are not integrated, so AMD APUs under ROCm get
only the editing models that run on the CPU. CPU and DirectML editions do not
advertise editing on an unsupported device. Inference on XPU/DirectML is not
implemented in this editing workflow.

Vulkan GPUs are matched by card name, not by PyTorch's device index. Ambiguous
identical GPUs are refused unless a single device is exposed to Vulkan using
`GGML_VK_VISIBLE_DEVICES`, so admission never checks one card and loads another.
When changing native build backends, use a fresh `--destination` directory to
avoid mixing incompatible runtime libraries.

To build the development Metal executable without model inference:

```sh
python scripts/build_edit_runtime.py --backend MPS
```

The runtimes built here (Metal on macOS, CPU and Vulkan on Linux) carry LocalSR's change
`packaging/patches/stable-diffusion-cpp-cond-file-one-step.patch`, applied to the pinned source
after checkout and checked by its SHA-256: `--cond-file` takes a prompt conditioning from a file
in place of the text encoder, and `--one-step` makes one model call, which Reflections needs.
Without those options every command runs as upstream's. The script refuses a source checkout
with any other change, and the runtime's `runtime.json` and `SOURCE-NOTICES.txt` name the
patch. The prebuilt Windows archives are upstream's and do not have the options.

The desktop refreshes the editing runtime when the active engine changes. A runtime
chosen by the user stays selected. The desktop discovers `.cache/edit-runtime/sd-cli` in development and
`engine/_internal/edit/sd-cli` (`sd-cli.exe` on Windows) in packaged builds.
`LOCALSR_EDIT_RUNTIME` or **Choose runtime…** (shown under the model row when
no runtime is found) can supply a current native executable. The backend checks
its required CLI controls before using it. Removing a bundle from the library
keeps components that another installed size of the same family still uses.

`scripts/refresh_edit_catalog.py` regenerates the catalog from the explicitly
pinned model revisions using metadata only. It also writes Reflections' three WindowSeat sizes
(kind `step_model`), LocalSR's own files, whose URLs follow `LOCALSR_MODELS_REVISION`; with the
revision set it checks the uploaded files' sizes and SHA-256 against the pinned ones. Updating a family requires reviewing
the matching components, runtime support and model license together.

Upstream references:

- https://huggingface.co/Qwen/Qwen-Image-Edit-2511
- https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF
- https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning
- https://github.com/microsoft/Mage
- https://huggingface.co/Comfy-Org/Mage-Flow
- https://huggingface.co/johnsor/Mage-Flow-Edit-Turbo-GGUF
- https://huggingface.co/black-forest-labs/flux-3-image-klein
- https://huggingface.co/unsloth/flux-3-image-klein-GGUF
- https://github.com/leejet/stable-diffusion.cpp/blob/f036d778c08c8dc7173adda072848cd89f22e47f/docs/models/flux3.md

Automated tests use simulated memory profiles and small fixtures, not real
weights. On our machines FLUX.2 klein 4B Q4_0, Mage-Flow-Edit-Turbo Q6_K (CPU on Mac)
and Qwen Image Edit 2511 Q2_K with and without Lightning have run at 512 px on a 16 GB
M1 Pro, and Q4_K_M with and without Lightning on a 16 GB graphics card; memory profiles of
the other Qwen bundles and sizes are estimated from their files. People run Edit on NVIDIA
cards with CUDA: FLUX.2 klein 4B at 1024 px and Qwen Image Edit on an RTX 4070 (#194), and
FLUX.2 klein 4B Q4_0 at 768 px in one to two minutes on a 4 GB RTX 3050 Laptop (#219).

### Limits in detail

These came from [Known limitations](../KNOWN_LIMITATIONS.md#edit-with-a-prompt).

- Mage-Flow-Edit-Turbo runs on the CPU on every system: on Metal its diffusion transformer gave
  blank white output, and under Vulkan on an AMD RX 9060 XT a collage of faces and noise. It then
  needs system memory instead of graphics memory and takes longer than a GPU edit (about 96 s at
  512 px on the M1 Pro, and about a minute on a 24-core Intel Core Ultra 7 270K Plus).
- A 16 GB Mac uses FLUX.2 klein 4B or Mage-Flow-Edit-Turbo by default. Qwen Image Edit 2511
  Compact (Q2_K) is listed there too, with the note "Needs most of the memory": a 512 px edit
  needs about 11 GB free with Quick and about 9.5 GB with Best, so it is refused while other apps
  hold the memory. Quick (Lightning, 4 steps) is about nine times faster than Best (40 steps) and
  follows the instruction less reliably when it removes an object or replaces a background.
- A batch edits its photos one after another and loads the model again for each one; its time is
  known before it starts only once two edits of every photo size in it were measured, so a folder
  of mixed shapes often shows no time until it runs. Photos cannot be added to a running Edit
  batch.
- The editing models are separate downloads of 5 to 28 GB. Qwen Image 2.1 is not offered for
  download because its licence allows research and evaluation only; **Use your own edit model…**
  takes your own files for Qwen Image Edit 2511, Qwen Image 2.1, FLUX.2 klein or
  Mage-Flow-Edit-Turbo.
