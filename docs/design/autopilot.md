# Autopilot: check a photo, then suggest the plan

Status: Planned for a release after 0.7.0 and after LocalSR's own models. Reviewed 2026-11-30
(GPT-6.2 Sol).

Written 2026-11-30. Analysis and design only; nothing here is built. Line numbers refer to
`495a9196` on `rc/0.7.0`, and every reference also names its function. Paths are relative to the
repository root. `localsr-train` is the private training repository (Forgejo), where the own
models are made. The review and what it changed are in section 14.

What Hermes asked on 2026-11-30:

- "could we train a evaluator that tried to help you with either "quick" "normal" or "best" what
  is wrong with the image, and then upscale it? i mean we would need a lot of input and somehow
  evaluate what is best with all the steps and the right order and whatever? is there anything we
  could build on top of or how would we make this? (only once all our models are done so not
  0.7.0)"
- "can you lay out and do all the architecute ... of that autopilot and then just safe it for a
  to do for a later release"

## Summary

Autopilot has two parts.

1. **A diagnosis** looks at a photo and says what is wrong with it and how much. It runs in the
   engine on the CPU, is meant to take well under a second, and uses what the file itself says
   (JPEG tables, ISO) together with a small network.
2. **A planner** in the host turns that into a suggestion for the pressed Quality. It chooses
   among a short list of complete plans, each of which was measured offline against the plain
   preset: degrade clean photos, run LocalSR's own steps, and compare with the clean original.

The suggestion appears in the Enhance panel with its reasons. The user accepts it with one click,
can look at it on the photo first, and can change every row afterwards. Nothing is ticked without
that click. Everything runs on the user's computer.

**The first release is small on purpose** (section 3): a Labs feature the user switches on, for
one photo at a time, checked on a click, for clear JPEG damage and clear noise only, suggesting
at most one fix. It has to prove one thing: that its suggestions make real photos better than
the preset alone at the same Quality and Size. Everything else in this document (blur, low
light, the choice of upscaler, batches, learned planning, video) is a later stage that starts
only after that proof.

## Where the agreed outline is changed

The outline in `localsr-autopilot-idea.md` holds in its main lines. These points are different
here, each with its reason:

| # | Outline | Here | Why |
| --- | --- | --- | --- |
| C1 | The step order is fixed by the registry. | The phases are fixed. Inside `restore`, JPEG, Noise and Blur are an ordered list the user can change (`fix_stages`; `moveFixStage`, `desktop/src/lib/fixStages.ts`; `DEFAULT_FIX_ORDER`, `src/localsr/core/steps.py`). The default runs JPEG, then Noise, then Blur (Noise before Blur so deblurring models do not reject noisy photos). The planner never emits an order. | The 11-22 lens run saw an SR model that deblurs amplify sensor noise (`localsr-train` `docs/STAGE6.md`), and the 0.8.0 restoration benchmark showed NAFNet deblurring rejecting noisy photos when run before Noise (28/28 refused, LPIPS 0.378 vs 0.340 with Noise first; JPEG before Noise 0.157 vs 0.185 reversed). |
| C2 | Labels are free and exact. | The recipe's parameters are exact. What can be seen, and whether a fix helps, are two further quantities with their own labels (5.1). | Noise of sigma 10 ruins a sky and is invisible in foliage. A JPEG save after noise removes noise. ISO can be high on a clean phone picture. |
| C3 | One list of defects. | Three classes: **act** (a fix exists and can be measured), **route** (changes the choice of model or adds a warning) and **offer** (named with a reason, never ticked by the planner). The first release has two act defects and nothing else. | Colour cast, halos and earlier upscaling have no step. Dust & scratches needs paint (`requires_mask`). Reflections runs a 7.9 to 13.5 GB generative bundle. Colourising is a wish, not a defect. |
| C4 | One small backbone. | Two views: crops at the photo's own pixels for noise, blur and JPEG; the whole picture reduced for content and light (later stages). The first release needs only the crops. | Noise and blocking disappear when a 24 MP photo is reduced to 224 px. Content and light cannot be seen in a 256 px crop. |
| C5 | Everything from the network. | The file is read first: JPEG quantisation tables, ISO. A plain-rules baseline without any network is built and gated first (5.3). | It costs nothing. The tables describe only the last save, which is why pixels are still needed for a forwarded picture. |
| C6 | Quick is a time budget. | A tier is a price of time in catalog units plus one acceptance threshold, so labels do not depend on the computer (6.2). | A budget in seconds differs per computer, and the search cannot be run per computer. |
| C7 | Quick / Normal / Best. | LocalSR has Quick and Best only (`quality` is `quick`, `best` or `custom`). Normal is a product change of its own (question 2). | It touches pins, recipes, workflows, shortcuts and Edit, not only autopilot. |
| C8 | v1 threshold rules, v2 imitates the search. | v1 chooses among complete plans that were each scored against the preset. A learned planner ranks the same list of plans and is built only if it beats the rules on held-out real photos (6.5). | Fixes chosen one by one can add up to a plan nobody measured: JPEG clean-up and denoising can each win alone and smear the same texture together. |
| C9 | A fix is worth its time. | With today's catalog a fix costs several times LocalSR's own upscaler: Noise on 12 MP is 79 units with NAFNet (`relative_time` 6.6 × 12 MP), the whole 4× upscale with LocalSR Photo S is 14 (0.075 × 192 MP). | At Quick the honest answer is often "no extra fix". Whether fast own 1× fix models are needed is decided by what Quick can suggest with the final catalog (question 3). |
| C10 | The search labels hold. | They hold for one catalog and one preset. The planner's data carries a fingerprint of both (6.4). | This is the technical reason behind "only once all our models are done". |

## 1. Goals and non-goals

**Goals**

- Say what is wrong with a photo in plain words, with a level, in under a second, without the
  GPU.
- Suggest a plan that is better than the preset alone on most photos where it speaks, and
  clearly worse on almost none (the harm gate, 7.3).
- Suggest, never decide: the user sees the finding and the exact change before anything is
  ticked, and one click undoes it.
- What `Use` applies is exactly what was shown, for the photo it was shown for.
- Extend 0.7.0's panel and the preview on the photo. No new kind of job and no new stage kinds.
- Everything local. No picture, score or plan leaves the computer.
- The same file leads to the same suggestion on every computer.

**Non-goals**

- No language model and no agent loop on the user's computer (Prior art explains why).
- The main suggestion uses classical models. More detail can offer an evidence-gated Kandinsky
  alternative that the user chooses explicitly.
- Output, device, tile size and precision remain user settings. A measured More detail
  alternative can carry a separate scale.
- No automatic dust removal, colour-cast correction or de-halo: there is no step for them.
- Not a quality score of the result. Autopilot plans before a job; it does not judge after it.
- Not in the first release: blur, low light, Content, the upscaler, offers, faces, many photos
  at once, video, a learned planner, checking without a click.

## 2. What it builds on

"In code" means present at `495a9196`. "Planned" means specified in `gui-070-round.md` on
`w/070-gui-spec` and not yet in the code, so this design may rely on it only after it is built.

| Existing | Where | State | Used for |
| --- | --- | --- | --- |
| Step registry, phases, parameters | `src/localsr/core/steps.py`; `docs/architecture/steps.md` | in code | The planner's slots. `strength` on Blur, JPEG and Noise (engine feature `fix_strength`). |
| Quality resolves models | `resolveRecipe` (`desktop/src/App.svelte:2649`), `applyPreset` (`:4024`), `chooseFixModel` (`desktop/src/lib/fixStages.ts:97`), `choosePresetModel` (`desktop/src/lib/plan.ts:810`) | in code | The baseline every suggestion is measured against. `resolveRecipe` chooses every fix model again from the saved pins whenever a tick or Quality changes. |
| Saved pins | `preset_pins`; `rememberFixModel` (`App.svelte:2874`) writes one | in code | A pin decides the model of its slot. `Use B` in today's preview calls `rememberFixModel` (`useCandidate`, `App.svelte:4359`), so it saves a default. A suggestion must not go that way. |
| Session picks, `1 changed by you`, `Reset` | gui-070-round, section 2, rules 4 to 7 | planned | If built, the natural home of a suggestion's model. This design does not depend on it (4.3). |
| Recipes | `applyRecipe` (`App.svelte:5047`), `recipeSettingsPatch` (`desktop/src/lib/recipes.ts:61`) | in code | The shape of a settings patch. A suggestion is applied by the host, not through this function. |
| Job plan | `plan_job`, `build_start_input` (`desktop/src-tauri/src/job_plan.rs:1007`, `:883`); `resolvePlan` (`plan.ts:307`); `jobPlanParity.test.ts` | in code | Unchanged. `build_start_input` turns `UiSettings` into `StartBatchInput`, which has other field names; a suggestion changes `UiSettings` and never a start input. |
| Preview on the photo | `docs/architecture/preview_patch.md`; `PatchAsk`, `PatchReplace` (`desktop/src-tauri/src/patch_preview.rs:130`) | in code | Looking at the suggestion on the photo. `PatchReplace` swaps one model; a second whole plan is new (4.2). |
| Times | `relative_time` in the catalog; `docs/architecture/model_speeds.md` | in code | The planner's cost. Some step models have no `relative_time` (CIDNet for Low light, DDColor). |
| Side services of the engine | `RegionService` (`src/localsr/worker/compare_regions.py:142`): one pending request per slot, an epoch that drops late answers | in code | The pattern for the diagnosis service. |
| ONNX Runtime on the CPU | `src/localsr/core/repair.py` (MI-GAN) | in code | The runtime for the diagnosis model. |
| Own-model training | `localsr-train`: `localsr_train/degrade.py`, `tools/bake_degradations.py`, `tools/degradation_matrix.py`, `tools/paired_stats.py`, `docs/EVAL_PROTOCOL.md`, `ops/pipeline.py` | in code | Data, judges, statistics and automation (section 9). |

## 3. The first release

| | First release (Labs) | Later, each only after the stage before it passed its gates |
| --- | --- | --- |
| Switching on | Settings › Labs, off by default | |
| When it checks | on a click (`Check this photo`) | for every opened photo, once cold and warm times and contention are measured |
| How many photos | one; with several selected there is no suggestion | per-photo plans for a selection (stage D) |
| Defects | clear JPEG damage, clear noise | motion blur, low light (stage B); routing by kind of picture, defocus, halos, text (stage C) |
| What a suggestion may change | at most one fix: tick it, its model, its strength | two fixes together, with the order measured (B); the upscaler and Content (C) |
| Content | only when Content is Photo; an illustration gets no suggestion | a kind-of-picture finding (C) |
| Quality | Quick and Best | Normal, if it exists by then |
| Size | Same size, 2× and 4×; at 3× it says `Not measured at 3×` | 3× |
| Planner | a table over complete plans | a learned ranking over the same plans (E), only if it beats the table |
| Diagnosis | file tags and pixel statistics, or a small CNN if it does better on the same gate | further heads |
| Cache | in the host's memory | kept in the queue database |
| Offers, faces | none | sentences behind `?` (C); faces only with the detector already installed |
| Video | none | stage F |

## 4. User experience

The working name in code is `autopilot`. The words in the window are question 1; the drawings
use `Found` and `Suggested`. The drawings show the first release.

### 4.1 In the panel

The lines sit in YOUR PHOTO, under Content, because they describe the photo. A 12 MP phone photo
at ISO 6400, Best pressed, after a click on `Check this photo`:

```
 Task ?       [● Upscale & restore ][ Edit          ]
 Quality ?    [ Quick              ][● Best         ]
 ────────────────────────────────────────────────────
 YOUR PHOTO                       4032 × 3024 · JPEG
 Content ?    [● Photo             ][ Illustration  ]
 Found ?      Strong noise
 Suggested    Tick Noise · NAFNet SIDD Width64 · Full
              adds about 3 min · 464 MB download
                                  [ Preview ] [ Use ]
 ────────────────────────────────────────────────────
 Fix ?
 ☐ Blur
 ☐ JPEG artifacts
 ☐ Noise
 ☐ Colour
```

States:

| State | Found | Suggested |
| --- | --- | --- |
| Labs switch off | absent | absent |
| Not checked yet | the button `Check this photo` | absent |
| Checking | `Checking this photo…` | absent |
| Checked, nothing clear | `No confident finding` | absent |
| A finding, a plan worth it | the finding in words | the exact change, the time it adds, any download, `Preview`, `Use` |
| A finding, no plan worth it at this Quality | the finding | `No extra fix at Quick` (and, when true, `Best would tick Noise`) |
| A finding, the settings already do it | the finding | `Already matches` |
| Applied here | the finding | `In use for this photo` · `Undo` |
| Applied for another photo, still ticked | this photo's own state | above it, one line: `Noise was suggested for IMG_0412.jpg` · `Undo` |
| Cannot check | `Not checked: <reason>` | absent |
| Several photos selected, a video, Edit, Content not Photo, 3× | `Not offered: <reason>` | absent |
| The helper model is missing | `Check this photo · 9 MB download` | absent |
| Failed | `Could not check this photo.` `Try again` | absent |

Rules:

1. **Never silent.** A finding or a suggestion changes no setting. `Use` does. Selecting another
   photo changes nothing either: ticks stay as they are, and a tick that came from a suggestion
   for another photo is named as such, with `Undo`.
2. **Plain words, no false precision.** Levels are `Slight`, `Clear`, `Strong`, and only `Clear`
   and `Strong` lead to a suggestion. JPEG damage reads `Heavy JPEG compression`, not a quality
   number: a forwarded photo can be blocky while its last save was at high quality. The `?`
   lists the evidence in a sentence each (`ISO 6400 in the file`, `Blocks along the 8-pixel grid
   in 7 of 9 places checked`) and says what the plan does about it.
3. **The exact change before `Use`.** The suggestion names the row, the model, the strength, the
   time it adds and the download it needs. `Use` never downloads; Start reads `Download 464 MB,
   then upscale` as today. An installed model wins when it was measured as nearly as good (6.3).
4. **"Already matches" is not "In use".** `In use` is shown only for a suggestion the user
   accepted with `Use` on this photo.
5. **One fix.** The first release suggests the one fix that measured best as a complete plan for
   this photo's findings. A photo that is both noisy and blocky gets the better of the two
   single-fix plans, and the `?` says that the other was found too.

### 4.2 On the photo

`Preview` opens Preview on photo with the suggested plan in slot `b`:

```
 Showing [ Original ][ Noise ][● 4× ]                    Show square   ?  ✕
 Plan    [ A  As set ][● B  Suggested ]                 [ Use B ][ Keep A ]
```

- Slot `b` takes a second whole plan (`PatchAsk.alternative`), which is new: today `b` is slot
  `a`'s plan with one model swapped.
- **Both sides are the same thing to compare:** the same region, the same output scale, and
  both run to their last step. A side that stopped early (a model is missing, `first_missing`)
  or is out of date says so on its segment (`B · not complete`), and `Use B` is disabled until
  both sides show their final step.
- The square opens on the checked place with the strongest finding. It is moved as always, by a
  click on the photo.
- `Use B` here is the suggestion's `Use` (4.3). It does not call `useCandidate`, which saves a
  pin.
- The preview is for looking. Its tested agreement with a job is narrower than a guarantee:
  one denoise case on the CPU within one level (`tests/test_patch_preview.py:291`), Low light
  and Reflections within two. The build adds the same test for each plan a suggestion can name,
  fix and upscaler together, on the GPU route as well.

### 4.3 What `Use` does

`Use` asks the host to apply one plan (`use_suggestion(plan_id)`, 8.3). The host applies it only
if it still is what the user saw:

- the plan belongs to the selected photo, and that file is unchanged (file identity);
- the settings it was computed from are the current ones (a settings revision counter);
- otherwise it refuses: `The photo or the settings changed.` The window shows it under `Suggested` as
  `Not used: the photo or the settings changed.`, with no instruction: the row recomputes by itself
  when the settings change and shows `Check this photo` by itself when the file changed
  (`autopilot-window-copy.md`, section 7).

What is written, per field, and what wins over what:

| Field | Who decides, strongest first |
| --- | --- |
| A row is ticked or not | the user's own tick or untick for this photo after the check; then the suggestion; then what was set |
| A fix's model | the user's choice in the row; then a saved pin for that fix and Quality; then the suggestion; then the preset |
| A fix's strength | the user's choice in the row; then the suggestion; then Full |
| The order of fixes | never changed by a suggestion |
| Everything else | never changed by a suggestion |

- A saved pin is respected: the planner is asked with the pinned model in the slot and only
  decides whether the fix is worth its time with it. No pin is ever written by `Use`.
- Because `resolveRecipe` chooses fix models again on every tick, the host records what `Use`
  wrote (`suggestion`: photo, plan, fields and values) and the resolver keeps those values for
  that photo, the way it keeps a hand-set model under `quality: custom`. When the planned picks
  of gui-070-round exist, the suggestion's model is such a pick and this record carries only its
  origin.
- `Undo` puts back only the fields that still hold the suggestion's value. A row the user has
  changed since is left alone.
- The job keeps the origin (`ResultUi` gains `suggested`), so a result can say that its plan was
  suggested and from which data.

### 4.4 Later stages

- **Stage B, more defects:** motion blur and low light, and plans with two fixes. Needs the
  order measurement (C1) and a new low-light label (5.1).
- **Stage C, routing and offers:** kind of picture, defocus, halos, earlier upscaling and text
  steer the upscaler and add notes; black-and-white, reflections and dust become sentences
  behind `?`, never part of a suggestion. A `Suggested` pill in the model lists of
  gui-070-round.
- **Stage D, many photos:** `One plan for all` or `Each photo its own plan`, confirmed on a
  `Show plans…` sheet that lists the groups. The confirmed plans are frozen, checked together
  and admitted to the queue in one transaction. Today each `start_jobs_checked` call is its own
  transaction (`admit_jobs`, `desktop/src-tauri/src/database.rs:617`), so a second group could
  fail after the first was queued. Ordinary Start stays available throughout.
- **Stage E, a learned planner** (6.5). **Stage F, video:** sampled frames, video compression
  data (`tools/bake_oldvideo.py`), a temporal head for flicker and shake. The request keeps
  `frame_index` so the message does not change.

## 5. The diagnosis

### 5.1 Three quantities, three labels

| Quantity | What it is | Label | Used for |
| --- | --- | --- | --- |
| **Recipe parameters** | what was done to the picture: noise sigma, JPEG quality, kernel | exact, from the recipe dict of `sample_recipe` (`localsr_train/degrade.py`) | auxiliary training targets only; never shown, never a planner input by themselves |
| **Visible severity** | how much of it a person sees in this picture | synthetic: the distance between the full render and the render with that one degradation left out, with the same random draws in both; real: the owner's label `none`, `slight`, `clear`, `strong` | the words in the Found line; the bins of the planner's table |
| **Chance that the plan helps** | how often this plan beat the preset on pictures like this one | from the search: the share of validation pictures in the same bin where the plan's gain was above the tie margin | the acceptance threshold (6.2) |

Things the review made explicit:

- The leave-one-out distance is a conditional change inside one synthetic render. It is
  comparable across pictures only when the noise field and every other draw are identical in
  both renders, so the bake holds the seed fixed across the ablations.
- Quantisation tables are evidence about the last JPEG save and nothing more. They raise or
  lower the finding; they never make one alone.
- ISO is weak evidence: a phone can deliver a clean ISO 3200 picture. It appears in the `?` and
  as an input, not as a finding.
- The owner's labels need all four levels, since the window uses `Strong`.
- **Low light (stage B) needs a new target.** In `degrade` the tone change is applied to the
  reference and the input alike (`apply_tone`, `degrade.py:310`), so today's pairs contain no
  darkness to remove.
- **Blur (stage B):** "the sharpest crop decides" fails for a sharp background sign beside a
  blurred face. Blur findings abstain when the checked places disagree strongly.

### 5.2 Outputs

First release: `noise` and `jpeg`, each with a severity, a `sure` flag and its evidence; the
places checked (`regions`); the file's ISO and JPEG tables. Later stages add, in this order:
`blur` (kind and extent), `lowlight`, kind of picture, `halos`, `upscaled`, `text`, and the
offer signals (`monochrome` from pixels, `reflections`, `dust`, `cast`). The message has room
for them (8.2); a missing key means "not looked for".

### 5.3 Two candidates, one gate

Both are built, and both face the real-photo gate of 7.2. The simpler one ships if it passes.

| Candidate | What it is | For | Against |
| --- | --- | --- | --- |
| **R. Rules** | No network. JPEG: the tables, plus the step in brightness across the 8-pixel grid against the steps beside it, measured on nine crops. Noise: a robust estimate of the high-frequency residual in flat areas (median absolute deviation), per channel, on the same crops. Thresholds fitted on the real validation set. | nothing to train, download or license; explainable; bit-for-bit portable in practice | misreads texture as noise and resized or double-saved JPEGs; knows nothing of what the eye forgives |
| **N. A small CNN from scratch** | 1 to 3 M parameters, under 12 MB. Input: nine 224 px crops at the photo's own pixels (a 3 × 3 grid, moved off flat and clipped areas). Heads for the two severities, their variance, and the recipe parameters as auxiliary outputs. | learns visible severity directly; extends to blur and the later heads | a file to ship and verify; the synthetic-to-real gap |

Later stages add a second view (the whole picture reduced to 448 px) for content and light. It
is a **second ONNX input with its own shape**, not an eleventh item in the crop batch. A
pretrained backbone (DINOv2-small) enters only then, only if kind of picture needs it and its
run time is earned (question 9).

Combining the crops: the median for noise and JPEG.

**v1 decision (2026-12-02): hybrid with model v7.** Candidate N v7 (`localsr_diagnosis_v1`,
5,686,948 bytes) reads noise and the rules (candidate R) read JPEG (with the tables). Noise
suggestions are only offered at the confidence the calibration gives (`sure`, section 7.1).

### 5.4 Size, speed, formats

Targets, excluding the decode: at most 150 ms on an M1 and 400 ms on a four-core laptop from
2017. The decode of a 24 MP JPEG is the larger part; the whole check is to stay under one second
on a 12 MP photo. Cold (first check after start, model load included) and warm times are
measured separately, and so is a check while a job runs.

| Platform | Format | Runtime | Note |
| --- | --- | --- | --- |
| macOS, Windows, Linux | ONNX, opset 17, fp32, one input of nine crops | ONNX Runtime, CPU provider, two intra-op threads, one inter-op thread, set explicitly | CPU on purpose: no contention with a job on the GPU, no first-use compile. |
| macOS, optional later | Core ML, fp16 | Neural Engine | Only if the CPU time annoys. |
| iOS and Android apps | Core ML; ONNX Runtime Mobile or LiteRT | | Not planned yet. |

Results are not promised to be byte-identical across processors (ARM and x86 round
differently). What is promised and tested: the level of every finding and the suggested plan are
the same on the three systems for the test set, and raw severities agree within a tolerance
fixed in the model's card. A severity closer to a threshold than that tolerance is `not sure`.

Candidate N is a catalog model with its own purpose (`ModelPurpose.DIAGNOSIS`: never a fix,
upscaler or preset choice, like `INPAINT` and `LOWLIGHT`), a pinned size and SHA-256, and a JSON
card (`outputs`, `schema`, `preprocessing`, `calibration`, the manifest hash). It is downloaded
on the first `Check this photo` after a visible prompt, never by itself.

### 5.5 Calibration

- **Severity to words.** A monotone curve per defect maps the raw output to the owner's four
  labels on the real validation set. The curve lives in the card, not in the weights.
- **What calibration cannot do.** It rescales a ranking. It cannot repair a ranking that is
  wrong on a camera or codec the validation set did not hold. Hence the splits of 5.6 and the
  per-device reporting of 7.2.
- **Sure or not.** A finding is sure when the predicted variance, the spread across crops, the
  distance to the threshold and (for JPEG) agreement with the tables are all inside bands fixed
  on the validation set. Only a sure `Clear` or `Strong` reaches the planner.

### 5.6 Data

**Clean sources** for training (first release: photos only): `lucid-cc0-v2-hc` and the
`lucid-cc0-v2` slice already on ddp (CC0, 256 px tiles; `docs/DATA_PROVENANCE.md`). Later stages
need whole pictures (a PD12M subset, cleared in the 11-08 licence review), the illustration sets
fetched for the anime models, and screenshots made here. Each new source needs a ledger row and
a rights record first (section 11).

**Degrading.** `sample_recipe` and `degrade` record every random choice of a pair. Needed on
top, in `localsr-train` with tests: a 1× mode (degrade at the photo's own pixels), the
leave-one-out renders with held seeds, real codecs and double saves as in
`tools/degradation_matrix.py`. A third of the set is clean.

**Look-alikes.** Pictures that look like a defect and are not one: film grain on purpose, fine
natural texture (sand, fabric, foliage), halftone scans, pixel art, night scenes. Synthetic
degradation cannot make these; they come from the clean sources and the real set.

**Real pictures**, validation and test only, on the owner's computers only:

| Set | Size | Gives |
| --- | --- | --- |
| ISO ladders, tripod, two cameras and two phones | 30 scenes × 6 to 8 steps | ranking within a scene. A ladder is a full-reference pair only where the low-ISO frame is aligned, exposure-matched and from the same processing; phones often fail that, and those ladders count for ranking only. |
| Re-saves and round trips | 200 photos × 8 routes; messengers by hand for 30 | JPEG damage of known history on real content |
| Everyday mix | 300 photos, four labels per defect by the owner on a small local page | AUROC per defect, the look-alikes |

**Splits.** By scene, by device and by processing lineage, never by file: every export, crop
and re-save of one scene is on one side. Tuning (thresholds, calibration, the score's weights),
validation and a sealed test part are fixed before any tuning. The sealed part holds scenes and
at least one device and one messenger route that appear nowhere else, and it is scored once per
release candidate, like the sealed DIV2K set of `docs/EVAL_PROTOCOL.md`.

## 6. The planner

### 6.1 A list of complete plans

The planner does not assemble a plan from parts. It chooses one entry from a **menu of complete
plans**, each of which the search ran from the first step to the saved picture.

- The baseline is always entry 0: **the preset as it is** for this Quality, Content and Size,
  with nothing added. Every gain is a difference to it.
- First release, per Quality and Size: `JPEG artifacts` at Light, Medium, Full; `Noise` with
  each preset-eligible noise model at Light, Medium, Full. About a dozen entries. The upscaler
  is the preset's and is not varied.
- Plans with two fixes are run in the same search on a quarter of the crops and reported, so
  stage B starts with data. They are not on the menu a user can be offered until they pass the
  gates themselves.
- Not on any menu: Colour, Reflections, Dust & scratches, Remove background, Faces, Kandinsky
  ImageSR, SeedVR2, FlashVSR, Edit, an own file. With one of the last five chosen as the main
  model there is no suggestion.

### 6.2 Choosing

For a photo with sure findings, the planner looks up each menu entry in the table (6.3) under
the photo's bins and takes

```
best = the entry with the highest  gain − λ(tier) × cost
suggest it if  chance_helps ≥ τ  and  gain − λ × cost > 0,  else suggest nothing
```

- `cost` is `relative_time` × megapixels of each added step's output, in the catalog's units
  (`docs/architecture/model_speeds.md`). It needs no measurement on the user's computer. A step
  without a `relative_time` cannot be on a menu until it has one; CIDNet for Low light has none
  today and works on a reduced copy of the photo, so its cost needs its own measurement.
- `λ` is the tier's price of time. Best: 0. Quick: one number in the same units for every
  Size, fixed in the search so that, on the 4× validation jobs, Quick's suggestions add on
  average at most half the upscale's cost. Same size has no upscale to compare with and uses
  the same λ.
- `τ` is the one acceptance threshold (the share of similar pictures the plan must have helped),
  fixed on tuning data and then left alone.
- A model that is `too_heavy` for the device (`fitFor`, `plan.ts:133`) or that the engine cannot
  run is removed from the menu first. A model a preset may not pick (`presetMayPick`,
  `plan.ts:67`) is never on it.
- The time the user sees comes from the existing cost line and this computer's measured times.
  The planner does not use them, so a suggestion does not change because a benchmark ran.

### 6.3 The table

```
entry[quality][size][plan][noise level][jpeg level] =
    { gain, spread, chance_helps, count, cost, models: [id, sha256] }
```

- `gain` is the mean score difference to the preset over the validation pictures in that cell;
  `chance_helps` the share above the tie margin.
- A cell with fewer than 30 pictures is empty, and an empty cell suggests nothing.
- **Installed first:** when the best entry needs a download and an installed entry's gain is
  within the tie margin, the installed one is taken.
- The file is `desktop/src-tauri/resources/autopilot.json`: readable, reviewable as a diff.

### 6.4 The search

- **Pictures.** Clean sources of at least 2048 px, reduced 4× with antialiasing to make the
  scene, then degraded with a recorded recipe. Work is done on 256 px crops; the reference is
  the clean crop at 256 × Size.
- **Running the plans.** Through the engine's own step functions, imported as a library at a
  pinned release tag, fp32. For each crop, each Quality and each Size: the baseline and every
  menu entry, complete. One line per run in the log, with the full plan, the baseline it was
  compared with, the recipe and every judge's value.
- **Crops against whole photos.** A crop is not a job: tiles, halos and whole-picture steps
  differ. On a representative subset (about 100 photos of 12 MP) the same plans run as real
  jobs. If the ranking of plans on crops and on whole photos disagrees beyond the tie margin,
  crop labels are not used for that plan.
- **Score.** Decided once on tuning data and then frozen: each judge's direction, its
  normalisation, and the tie margin below which two results count as equal. The score is the
  mean of two votes, fidelity (PSNR-Y) and the deep-feature family (LPIPS-Alex and DISTS as one
  vote), as in `docs/EVAL_PROTOCOL.md`. **A-FINE and TOPIQ take no part in making the table**,
  neither as a term nor as a veto, because a veto also decides which labels ship. They are
  reported beside the results where their terms allow it (section 11).
- **Does the score see what people see?** Checked on blind pairs that were not used to set the
  score: about 150 pairs chosen to include colour shifts, smoothed texture, text and faces. The
  score's agreement with the owner's choice is reported with its interval, against a simple
  baseline (PSNR-Y alone). It must beat the baseline with the interval excluding zero and reach
  about 70 %; if not, the table is not built from this score.
- **Fingerprint.** The table carries the ids and SHA-256 of every model in it, the preset
  baseline per Quality, Content and Size, the `localsr` tag, the score's frozen definition and
  the data version. The host drops an entry whose model or baseline differs from what is
  installed. A test fails when a preset-eligible fix model is neither in the table nor listed as
  left out with a reason (the pattern of `tests/test_relative_time.py`). A changed model means
  its entries are run again; a changed preset means the baseline and every entry of that
  Quality are.
- **Two back ends.** Shards may run on ROCm (ddp) and CUDA (Kaggle). They need not match bit
  for bit. On a shared set of crops the ranking of plans must agree within the tie margin; that
  check gates mixing their logs.

### 6.5 A learned planner (stage E)

A small head on the diagnosis features predicts, per menu entry, the gain over the preset. It
ranks the same complete plans, with the same λ, τ, menu rules and fallbacks. It is built only if
the table leaves measurable improvement on the table: on held-out real photos the best plan in
hindsight must beat the table's choice by more than the tie margin often enough to matter. And
it replaces the table only if it then beats it on the sealed real set. Its predictions are
versioned apart from the diagnosis (`gains_version`), since they are tied to a catalog and the
findings are not.

## 7. Evaluation and release gates

Each gate is checked on the release candidate. A failed gate means no release of that part,
except where a decision below narrows a gate for v1.

### 7.1 Diagnosis, held-out synthetic

- Severity against the leave-one-out label: Spearman at least 0.9 for noise and JPEG.
- A clean picture gets no sure finding in at least 98 % of cases.

**Decision for v1 (model v7, hybrid: network noise + rules JPEG):** the real gates (section 7.2)
are the release gates for v1, and gate 7.1's 0.9 synthetic noise mark stays a target for the next
model. On the held-out synthetic ladder, v7 hybrid reaches:

- Real camera noise (PolyU proxy for 7.2): AUROC **0.94** (0.943 overall; Canon 5D2 0.93,
  Canon 600D 0.88, Canon 80D 0.99, Nikon D800 0.96, Sony A7II 1.00).
- Clean pictures without a sure finding: **45/45** (100 %).
- JPEG Spearman against leave-one-out SSIM-Y (from rules): **0.92** (0.9238; against recipe
  quality 0.9328; 63/63 monotone steps; fit split sure 76.9 % found, 0 % clean false, 0.8 % wrong).
- Synthetic noise Spearman against leave-one-out SSIM-Y: **0.81** (0.8059 overall; 0.74 on texture
  scenes, 0.87 on other scenes; 56/56 Gaussian and 41/42 camera-noise monotone steps) — 0.09 short
  of gate 7.1's 0.9 target, which stays the target for the next model.
- **Noise suggestions are only offered at the confidence the calibration gives (`sure`):** with
  v7's fitted calibration (`margin` 0.02, `noise_spread` 0.05, `variance_max` 1e+30), **53.7 %**
  of clear or strong noise pictures on the fit split are `sure` (**1.2 %** clean false, **0.6 %**
  wrong, within the 2 % limits) and **58 %** on the held-out ladder (**0 %** clean false). On the
  100 PolyU real noisy shots, 8 read clear or strong and **0 of 8** are `sure` (53 read none, 39
  slight), so real camera noise rarely triggers a noise suggestion until the next model or real-set
  calibration fit raises `sure` recall.

### 7.2 Diagnosis, real pictures (the gates that count)

Reported per defect, per device and per processing route, never only as one number:

- Ladders: severity rises with ISO in at least 95 % of neighbouring steps.
- Everyday mix: AUROC at least 0.9 for "clear or strong noise" and "clear or strong JPEG damage"
  against the owner's labels.
- Look-alikes: at most 5 % get a sure finding of the defect they imitate.
- A device or route in the sealed part that the tuning never saw must not fall below 0.85.
- Candidate R and candidate N are compared on exactly this gate.

### 7.3 The suggestion: precision, coverage, harm

Measured at the same Quality and Size as the preset it is compared with, per defect and per
tier, each with its interval:

- **Action precision:** of the suggestions made, the share that are better than the preset.
- **Coverage:** of the photos the owner labelled `clear` or `strong`, the share that got a
  suggestion.
- **Harm:** of the suggestions made, the share that are clearly worse than the preset.
- Ties are counted as ties, in their own column.

Offline, on the real pairs that qualify (5.6): precision's interval must lie above one half, and
the suggestion must beat "always tick the fix" and "never tick it".

### 7.4 Blind comparison with the owner

Whole pictures, the preset against the suggestion, sides shuffled, on photos from the sealed
part that received a suggestion. Answers: A, B, no difference, and a mark for "clearly worse".

- **For the Labs release:** 60 photos. At most 1 clearly worse (with 60 photos that bounds harm
  at about 8 % with 95 % confidence; 3 of 60 would only bound it at about 13 %, which is why
  the draft's "5 %" was not evidence). Preferred in more than half of the non-tied pairs, with
  the interval reported.
- **For leaving Labs:** 150 photos, at most 2 clearly worse (a bound of about 4 %).
- Each "clearly worse" is written up as a failure case with its picture.
- One person rates. If the owner can arrange a second rater for the leaving-Labs gate, their
  agreement is reported; if not, the gate says so.

### 7.5 In the app

- Check time, cold and warm, on the M1 and on the slowest supported computer; memory under
  300 MB; no network request (asserted in a test).
- The decision tolerance of 5.4 holds across macOS, Windows and Linux.
- `Use` applies exactly the plan on screen or refuses (4.3); tested with a changed file, a
  changed setting, a changed selection and a late answer.
- The preview's two sides are comparable or marked (4.2).

### 7.6 When it does not suggest

- No sure `Clear` or `Strong` finding, an empty cell, or a chance below τ.
- Not what was measured: Content not Photo, 3×, RAW before development, HDR and 16-bit sources,
  CMYK, pictures under 96 px or over the engine's pixel limit, a video.
- Edit, a temporal video model, Kandinsky ImageSR or an own file as the main model.
- Several photos selected. A job runs or waits (settings are locked anyway).

Failure cases to test before release, each with pictures in the real set: grain as style; fine
natural texture; a halftone scan (reads as noise and as JPEG); a photo of a screen; a picture a
phone already denoised hard; a resized JPEG whose blocks are no longer 8 px; a noisy picture
saved at low JPEG quality.

## 8. Engine, host and window

```
 window (Svelte)                 host (Rust, Tauri)                    engine (Python worker)
 ───────────────                 ──────────────────                    ──────────────────────
 EnhancePanel                    autopilot.rs
   Check this photo ─request_diagnosis─► generation, grant, cache (memory)
   Found, Suggested  ◄─snapshot─   planner: autopilot.json
   Use / Undo ─use_suggestion───►   validate, write UiSettings, record origin
   Preview ─request_patch (b)──► patch_preview.rs (`alternative`)
                                 worker.rs ── diagnose_request ───────► worker/diagnosis.py
                                           ◄─ diagnosis | diagnosis_failed   DiagnosisService (own thread)
                                              | diagnosis_cancelled    core/diagnosis.py
                                                                         decode, crops, file tags,
                                                                         rules or ONNX Runtime CPU
```

### 8.1 Where the diagnosis runs

| Option | Verdict |
| --- | --- |
| Inside the media probe (`media_probe_request`, `server.py:918`) | No. The probe runs for every file in the job loop; this is opt-in work. |
| A request in the job loop, like `patch_request` | No. It would wait behind a running job and needs no GPU. |
| **A side service of the engine, like `RegionService`** | **Yes.** Its own thread, CPU only. The engine has the decoders (`core/image_io.py`) and ONNX Runtime. The review agrees. |
| In the host (Rust) or in the window | No. A second set of decoders; the window never reads media files. |

### 8.2 Messages

Engine feature `diagnosis` in `engine_info.features`. Additive. Schema in
`protocol/worker-protocol.schema.json`, fields pinned in `tests/test_worker_protocol_contract.py`.

```json
{"type": "diagnose_request", "data": {
  "request_id": "0b6f…", "generation": 41,
  "media_path": "/…/IMG_0412.jpg", "frame_index": -1,
  "model_id": "localsr_diagnosis_v1", "model_path": "/…/localsr_diagnosis_v1.onnx",
  "max_crops": 9, "threads": 2}}

{"type": "diagnosis", "data": {
  "request_id": "0b6f…", "generation": 41, "media_path": "/…/IMG_0412.jpg",
  "file_identity": {"size": 4812377, "modified": 1795000000, "inode": 99123, "device": 16777230},
  "schema": 1, "preprocessing": "p1", "model_id": "localsr_diagnosis_v1", "calibration": "c1",
  "defects": {
    "noise": {"severity": 0.71, "level": "strong", "sure": true,
              "evidence": {"iso": 6400, "crops_over": 8}},
    "jpeg":  {"severity": 0.31, "level": "slight", "sure": true,
              "evidence": {"table_quality": 92, "grid_crops": 2}}},
  "regions": [{"x": 1024, "y": 768, "size": 224, "noise": 0.78, "jpeg": 0.28}],
  "elapsed_seconds": 0.31}}

{"type": "diagnosis_failed", "data": {"request_id": "0b6f…", "generation": 41,
  "media_path": "/…/IMG_0412.jpg", "reason": "unsupported",
  "error_message": "HDR pictures are not checked yet."}}

{"type": "diagnosis_cancelled", "data": {"request_id": "0b6f…", "generation": 41}}
```

- **Every request ends in exactly one of three answers.** The service holds one pending request;
  a newer one replaces it and the replaced one is answered `diagnosis_cancelled`. A check that
  is already running finishes (it is sub-second) and is answered.
- The engine reads the file's identity when it opens the file and returns it. The host keeps an
  answer only if `generation` is the newest for that photo and the identity equals the one the
  host holds; a late answer about an earlier file at the same path is dropped.
- With candidate R there is no `model_id` and no file to load.
- The model file is checked against the catalog's SHA-256 before loading, and the request
  against the schema (`request_validation.py`).
- No picture is sent back. Later stages add keys under `defects` and, for stage E, `gains` with
  its own `gains_version`.

### 8.3 Host

- **Grants.** The host sends only the path of a media row it holds, as for every job and patch.
  The window names a `media_id`, never a path.
- **Cache.** In memory, at most 256 entries, keyed by file identity, `preprocessing`, model
  SHA-256 and `calibration`. Nothing is written to disk in the first release.
- **Plan.** `RuntimeStatus.autopilot` for the selected photo: computed from the cached
  diagnosis, the settings, the catalog and the capabilities. It carries a `plan_id` (a hash of
  the photo's identity, the settings revision, the table's version and the chosen entry), the
  exact fields it would write, the cost and the download.
- **`use_suggestion(plan_id)`** recomputes the plan, compares the id, and on a match writes the
  fields into `UiSettings` (so `build_start_input` and `plan_job` see ordinary settings) and
  records the origin in `runtime.autopilot.applied`. On a mismatch it refuses with the sentence
  of 4.3. `undo_suggestion` reverts the fields that still match.
- **`request_diagnosis(media_id)`**; the Labs switch is a host preference like `preview_patch`
  (`set_preference`, `desktop/src-tauri/src/commands.rs:1076`).
- **Preview.** `PatchAsk.alternative`: slot `b`'s plan is slot `a`'s settings with the
  suggestion's fields, built by the host from the `plan_id`, resolved and checked like slot `a`.
- **While a job runs** on the CPU device the host does not send a check; with a GPU job it does,
  on two threads at low priority.
- **No change** to `job_plan.rs`, `plan.ts` or their parity fixture. The planner exists once, in
  Rust; the e2e fake host gets canned plans.

```ts
interface AutopilotPlan {
  plan_id: string; media_id: string; quality: 'quick' | 'best'; data_version: string;
  state: 'suggest' | 'matches' | 'nothing_at_quality' | 'none';
  change?: { fix: 'jpeg' | 'noise'; model_id: string; strength: number;
             held_by?: 'pin' };                    // exactly what Use writes
  reason: { code: string; args: Record<string, number | string> };   // the window owns the words
  added_cost: number; download_bytes: number;
  applied?: { media_id: string; fields: Record<string, unknown> };
}
```

#### More detail

`UiSettings.suggest_look` is a remembered preference and defaults to `natural`. The host
sets `look_available` when a live rule can match the checked photo on this hardware.
`more_detail` with Best can add an alternative in `AutopilotPlan.alternatives`. The
alternative carries its own plan ID, scale, download size, estimate, bundle ID and creativity.
The main suggestion retains its change and estimate. When the whole-job estimate exceeds
1,200 seconds, the host supplies `more_detail_too_slow` with the estimate and withholds the row.
Changing Look or the generative table invalidates the previous IDs.

The rule table in `desktop/src-tauri/resources/generative.json` records the measured bundle,
diagnosis inputs, scores and coordinator-approved blind comparison. It requires the sample
and diversity bounds, both perceptual medians and win rates, the PSNR-Y bound, and the blind
comparison with zero changed faces or letters. The shipped 4× Faithful and 1× Balanced
candidates have `live: false`. The on-device 4× guard set included six eye-check pairs with
changed letters. The same-size set included one. The 4× gate also requires scores against
the best classical model per input for the inputs selected by the app's guards.

The host checks the photo diagnosis, including the E4 detail ratio and long side, and requires
DBNet and face detector readings. It withholds the alternative for faces, detected text,
other content, old scans, film grain, monochrome photos, the measured bright and astro-like
guards, and video. It uses the Q8 catalog RAM and VRAM floors and RC2's minimum free graphics
memory for the CUDA/ROCm ladder. Start still checks the live runtime conditions.

Preview resolves the alternative in slot B without saving settings. Use makes one Undo
record, including the model, scale and creativity. For the same file with the applied bundle
selected, the original Suggested card comes back as `matches` with `applied.kind = "more_detail"`.
An independently selected Kandinsky bundle follows the `main_model` refusal.

### 8.4 Window

- `EnhancePanel.svelte`: the two lines and their `?`; `desktop/src/lib/autopilot.ts`: reason
  codes to sentences, levels to words.
- `App.svelte`: calls `use_suggestion` and `undo_suggestion`; `resolveRecipe` keeps the fields
  listed in `applied` for that photo.
- `PreviewPatch.svelte`: the `Plan` row, the `not complete` and `out of date` marks per side.
- `SettingsSheet.svelte`: the Labs switch.

### 8.5 Where the code lives

| Part | Place |
| --- | --- |
| Crops, file tags, rules or inference, combining, calibration | `src/localsr/core/diagnosis.py` |
| The service thread | `src/localsr/worker/diagnosis.py`; wiring in `server.py` beside `compare_regions` |
| Messages and schema | `src/localsr/protocol/messages.py`, `protocol/worker-protocol.schema.json`, `protocol/README.md` |
| Catalog entry (candidate N) | `src/localsr/core/model_catalog.py` |
| Cache, planner, commands | `desktop/src-tauri/src/autopilot.rs` (+ tests), `commands.rs`, `types.rs`, `patch_preview.rs` |
| Planner data | `desktop/src-tauri/resources/autopilot.json`, written by `scripts/export_autopilot.py`; `tests/test_autopilot_data.py` pins it against the catalog and the presets |
| Window | `desktop/src/lib/autopilot.ts`, `EnhancePanel.svelte`, `PreviewPatch.svelte`, `App.svelte`; `desktop/e2e/autopilot.e2e.ts` |
| Training, baking, search | `localsr-train`: `localsr_train/diagnosis/`, `tools/bake_diagnosis.py`, `tools/autopilot_search.py`, `docs/AUTOPILOT.md` |
| Architecture page after the build | `docs/architecture/autopilot.md` |

### 8.6 Privacy

- The check runs in the engine on the user's computer. There is no upload, no telemetry and no
  remote model; a test asserts that the feature opens no socket.
- Findings live in the host's memory and go when the app quits.
- From the file's tags only ISO and the JPEG tables are read. Crash reports must not carry
  findings or file names; that is checked against `crash_reports.rs` in the build.
- Training never uses users' pictures. The owner's real pictures are used with his explicit
  consent, stay on his computers (ddp, the Mac) and are never uploaded to Kaggle or Colab.

## 9. Training infrastructure

Reuse `localsr-train` as it is: its config and checkpoint format, the pipeline driver
(`ops/pipeline.py`, `ops/gate_curve.py`), the evaluation lane on the Radeon VII, the compute log
(`tools/compute_log.py`) and the paired statistics (`tools/paired_stats.py`).

- **Baking** is CPU work on ddp (`tools/bake_diagnosis.py`, modelled on
  `tools/bake_degradations.py`): crops, recipes, the leave-one-out renders, into shards with a
  `manifest.jsonl` and SHA-256 per file under `/mnt/data/autopilot/bake/`.
- **Training candidate N** on the RX 9060 XT (ROCm, fp16), about an hour per run. The shards are
  CC0, so Kaggle or Colab may hold them as a private dataset.
- **The search** is independent per crop and cut into shards of about two hours for ddp, Kaggle
  (about 30 h a week) or Colab. Each shard is deterministic from its seed on one back end and
  writes JSON lines; a merge step checks that no crop is missing or doubled.
- **Real pictures** live under `/mnt/data/autopilot/real/` on ddp with a manifest of scene,
  device and lineage; evaluation on them runs only there or on the Mac.
- **Reproducibility.** Seeds in the config; manifest and split hashes in every checkpoint; the
  sealed part fixed by scene, device and route before tuning; the table and the card record the
  data version, the fingerprint of 6.4 and the commit of `localsr-train`. Two seeds for the
  final candidate N, reported as mean and spread.
- **The export guard has to learn the new sources.** `localsr_train/provenance.py` certifies
  only the lucid sets and four named warm starts today (`CC0_DATASETS`, `CLEAN_PRETRAINED`). It
  cannot yet say that a model trained on PD12M, CC BY illustration sets or from DINOv2 may ship.
  For the first release (lucid only, from scratch) it is sufficient as it is.

## 10. Prior art

| Work | What it does | Taken | Not taken |
| --- | --- | --- | --- |
| **Topaz Photo AI, Autopilot** (docs.topazlabs.com/topaz-photo/functions/autopilot-and-configuration) | Analyses file type, metadata (ISO, camera, lens), noise severity and type, subject and its blur, faces and their quality, image size. Applies filters on import; green marks show what it chose; preferences set thresholds per filter; `Apply Autopilot` on a selection overwrites existing settings. | Reading the file's metadata (C5); marking what was chosen; thresholds as data. | Applying on import without asking; overwriting a batch's settings. Its changelog lists a later preference that stops Autopilot from turning filters on by itself; that is the default here. |
| **RestoreAgent** (Chen et al., NeurIPS 2024, arXiv 2407.18035) | A fine-tuned LLaVA picks tasks, order and model. Labels come from an exhaustive search over orders and models, scored by the sum of standardised PSNR, SSIM, LPIPS and DISTS; about 23k pairs. | Scoring **complete** pipelines against a reference with a standardised sum, which is what section 6 now does. | An 8 B multimodal model at run time. No code grant was found, so ideas only. |
| **AgenticIR** (Zhu et al., ICLR 2025, arXiv 2410.17809) | Perception with a fine-tuned DepictQA, GPT-4 schedules, tools run, a reflection step may roll back. Learns order rules by trying every order. | Its order findings as hypotheses for C1: deal with blur before enhancing content, and for denoising against JPEG removal the order made no significant difference. | LLM calls and trial-and-rollback per picture. No code grant was found, so ideas only. |
| **4KAgent** (Zuo et al., NeurIPS 2025, arXiv 2507.07105) | A profile sets the goal; a perception agent (a VLM plus CLIPIQA, TOPIQ, MUSIQ, NIQE) plans; each step runs every tool and keeps the output with the best no-reference score (Q-MoE), with rollback. | The profile idea is Quality. "Run candidates and compare" is what the preview's A and B offer, with the user as the judge. | Running every tool on every picture (the paper's experiments used two RTX 4090). No-reference scores as the judge: they reward invented sharpness. Code is Apache-2.0; nothing is needed from it. |
| **DA-CLIP** (Luo et al., ICLR 2024, arXiv 2310.01018) | A controller on a frozen CLIP predicts a degradation embedding that classifies ten degradation types and steers a restoration model. | Evidence that a pretrained image encoder separates degradation types (a later stage). | CLIP ViT-B/32 is about four times the size wanted, it classifies the type without a severity, and it was trained on a mix of research datasets. Code is MIT. |
| **RL-Restore** (Yu et al., CVPR 2018, arXiv 1804.03312) and **SimpleCall / Restore-R1** (arXiv 2512.18599) | A small learned policy picks tools from a toolbox, with no language model at run time; the second trains its policy with a multimodal model as the judge and then runs one fixed plan per picture. | Support for the main decision: a small model that plans once is enough. | Reinforcement learning. With exact references a supervised search is simpler and reproducible. |
| **FBCNN** (Jiang et al., ICCV 2021) | Predicts the JPEG quality factor as part of blind JPEG restoration. It is `fbcnn_color` in the catalog. | A cross-check for the JPEG finding on the validation set. | Running it for diagnosis: it is a full restoration model. |

The papers and Topaz's pages were read on 2026-11-30 from their arXiv and documentation pages;
no code was run. The order claims of AgenticIR and RestoreAgent are paraphrased and should be
re-read in the papers before C1 is argued from them. The reviewer confirmed the code licences of
4KAgent (Apache-2.0) and DA-CLIP (MIT) and likewise found no code grant for AgenticIR or
RestoreAgent.

## 11. Licences

Rights are recorded per artifact, not per project. Before anything ships, a manifest row exists
for each file with: its SHA-256; whether commercial use is allowed; whether **redistribution**
is allowed (a separate field in the catalog, `redistribution_allowed`; `presetMayPick` checks
only commercial use); the upstream source; the notice to carry. `tests/test_autopilot_data.py`
refuses a table entry or a helper model without a complete row.

| Thing | Licence | Standing |
| --- | --- | --- |
| Candidate R (rules) | LocalSR's own code | Nothing to clear. |
| Candidate N's weights | the licence chosen for the own models | Shippable when trained from scratch on the lucid sets, which the export guard already certifies. |
| DINOv2-small (a later stage) | Apache-2.0 for code and weights, stated by Meta | Eligible. The owner decides whether its training data fits "licence-clean" (question 9). The export guard needs a rule for it first. |
| ImageNet-pretrained checkpoints | per checkpoint; ImageNet's own terms restrict its use | Not used without clearance of the exact file. |
| ONNX Runtime | MIT | Already shipped. |
| YuNet (a later stage) | MIT | Already integrated, but its existing path downloads the file on first use (`_detector_model_path`, `src/localsr/core/face_detection.py`). Autopilot uses it only when it is already installed. |
| LPIPS, DISTS | BSD-2-Clause, MIT (code) | The judges that make the table. |
| A-FINE | Apache-2.0 code; weights for evaluation only (`docs/EVAL_PROTOCOL.md`, section 3); the standalone checkpoint's grant was not verified | Independent reporting only, where the terms allow. No part in making the table. |
| TOPIQ through pyiqa | non-commercial; the owner's decision is pending | Left out until cleared. |
| Training data | CC0 as listed in `docs/DATA_PROVENANCE.md` | New sources get a ledger row and a rights row before any download. |
| Real validation pictures | the owner's own, with his consent | Never training, never shipped, never uploaded. |

## 12. Risks

| Risk | What is done |
| --- | --- |
| **Visible damage is not the same as a useful fix.** A clear finding does not mean the fix improves the picture. | Three separate quantities (5.1); every plan measured complete against the preset; `chance_helps` and τ; precision and harm gates on real photos (7.3, 7.4). |
| **`Use` applies something else than was reviewed.** | `plan_id` tied to file identity and settings revision; the host applies or refuses; the origin is recorded; no pin is written; tests for each stale case (7.5). |
| **Synthetic to real.** | Real-only release gates, splits by scene, device and lineage, a sealed part with an unseen device and route, calibration that is not asked to fix a wrong ranking. If the gates fail twice, the scope shrinks to JPEG. |
| **The score rewards the wrong output.** Smooth results win PSNR; a wrong texture can win LPIPS and DISTS together. | Frozen definition; checked on separate blind pairs with colour, texture, text and faces; must beat PSNR alone with an interval. |
| **The catalog or a preset moves.** | Fingerprint of models and baseline; affected entries are dropped by the host and run again. Building it after the own models are done. |
| **Fixes cost too much for Quick (C9).** | Reported from the first search. `No extra fix at Quick` is an honest state of the window. |
| **It reads as magic and gets the blame.** | Opt-in Labs, a click to check, plain evidence, `No confident finding`, one fix, one-click `Undo`. |
| **Compute is unknown.** | The pilot of L0 before any number in section 13 is relied on. |

## 13. Milestones

Effort is in build days (a coordinator with workers, as the 0.7.0 rounds were built) and is an
estimate. **GPU hours are arithmetic on unmeasured inputs.** The pilot measures, per plan run:
decode, the steps, the judges, the cache's effect, on ROCm and on CUDA, at each Size and for
small and large menus. Until then the figures below say only what the arithmetic gives.

First release:

| # | Milestone | Contains | Effort | GPU-h | Owner |
| --- | --- | --- | --- | --- | --- |
| L0 | Decisions and pilot | the open questions; the menu against the then-current catalog; a pilot of 50 crops, stratified by Size, menu size, cache state and back end | 1 to 2 days | under 1 | answers |
| L1 | Data | the 1× mode and held-seed ablations in `degrade.py`; `bake_diagnosis.py`; the real sets with scene, device and lineage; the labelling page | 3 to 5 days | 0 | about 3 h (a pilot budget): ladders, picking 300 photos, labels |
| L2 | Diagnosis | candidate R; candidate N with two seeds; calibration; gates 7.1 and 7.2 for both | 3 to 5 days | 2 to 4 | |
| L3 | Search and table | complete plans against the preset on about 1,000 crops × 3 sizes × 2 qualities; the whole-photo subset; the score check on 150 blind pairs; λ and τ; gate 7.3 | 4 to 6 days | 4 to 9: about 78,000 plan runs (6,000 crop, size and quality cells × 13 plans) at an assumed 0.2 to 0.4 s each with the judges, plus 1 to 2 for the two-fix plans; the pilot decides | 20 min of blind pairs |
| L4 | Engine and host | the service, messages, cache, planner, `use_suggestion`, the preview's `alternative` | 4 to 6 days | 0 | |
| L5 | Window | the two lines, `Use`, `Undo`, the Plan row, the Labs switch, e2e | 3 to 5 days | 0 | a look at the mock-up first |
| L6 | Labs release | gates 7.4 and 7.5, failure cases written up, the architecture page | 2 to 3 days | 0 | 20 min blind comparison |
| | **First release** | | **20 to 32 days** | **about 7 to 15** | |

Later stages, each started only when the one before it is out of Labs or the owner says so:

| Stage | Contains | Note on compute |
| --- | --- | --- |
| A | Leaving Labs: the 150-photo comparison; checking every opened photo if the measured times allow; the cache in the database | none |
| B | Motion blur, low light with its new target, two-fix plans, the order measurement (300 crops × 6 orders = up to 1,800 extra plan runs before the cache) | the menu grows several-fold |
| C | The whole-picture view, kind of picture, routing of the upscaler, offers | the upscaler becomes part of the menu; heavy upscalers dominate the cost |
| D | Many photos: frozen plans, one admission | none |
| E | A learned ranking over the menu, if the table leaves gain unused | a larger search for training data |
| F | Video | its own data |

The figures agreed with the owner before the review were about 15 to 25 GPU-h for a rule-based
v1 over the whole scope and 40 to 80 for a learned v2. They rested on an assumed 15 s per crop
and size (2,000 runs = 8.3 h, 12,000 runs = 50 h). They remain the planning ceiling for stages
B to E together, to be replaced by measured numbers after L0.

## 14. Review

One review, by GPT-6.2 Sol on 2026-11-30, read-only against LocalSR `495a9196`, the GUI design
and `localsr-train` `d86c930`. (Gemini Neon, first planned, was out of quota.) Its verdict: keep
the diagnosis in the engine and the planning in Rust; start with an opt-in, single-photo Labs
feature for clear JPEG damage and noise that proves its suggestions help real photos at the same
Quality and Size. Each code claim below was checked in the source before it was acted on.

| # | Finding | Verdict | Reason, and where it went |
| --- | --- | --- | --- |
| 1 | Critical. The per-slot selector can assemble a plan the search never scored; the gain key omits the other steps, Size and the baseline; a per-slot learned head inherits it. | **Accept** | Correct, and the largest change. The planner now chooses among complete plans scored against the actual preset, with one threshold, a logged baseline and invalidation when either changes; a learned planner must beat the table on held-out real photos (6.1 to 6.5, C8). |
| 2 | Critical. The real-photo gates show ranking better than safety: ladders are not clean references, a hash split leaks scenes, 3 of 60 does not support a 5 % harm ceiling, calibration cannot fix a wrong ranking. | **Accept with change** | All four points hold; the arithmetic on 60 photos was checked. Splits by scene, device and lineage; ladders are pairs only when aligned and exposure-matched; precision, coverage and harm with intervals; 1 of 60 for Labs, 2 of 150 for leaving it (5.5, 5.6, 7.2 to 7.4). Changed: there is one rater, so held-out raters become a second rater if the owner can arrange one. |
| 3 | High. Recipe parameters, visible severity and treatment benefit need separate labels; hold random draws across ablations; tables describe only the last save; a `strong` anchor; low light needs a new target. | **Accept** | Checked: `apply_tone` is applied to reference and input alike (`degrade.py:310`), so today's pairs hold no darkness to remove. Section 5.1; low light moved to stage B with that condition. |
| 4 | High. Metric agreement can reward the wrong output; an A-FINE veto changes which labels ship. | **Accept** | The draft's claim that a guard leaves the shipped table untouched was wrong. A-FINE and TOPIQ are out of label making; the score is frozen and checked on separate blind pairs against a PSNR baseline (6.4, 11). |
| 5 | High. The draft treated planned GUI behaviour as existing code; `Use B` writes a pin; a patch must be validated and tied to the photo and the settings; `StartBatchInput` has another shape. | **Accept** | Checked: no `sessionPicks` in the code; `useCandidate` (`App.svelte:4359`) calls `rememberFixModel` (`:2874`), which writes `preset_pins`. Section 2 marks what is planned; 4.3 and 8.3 define per-field precedence, `plan_id`, the recorded origin, `Undo` of still-matching fields, and writing `UiSettings` only. |
| 6 | High. The preview's parity with a job is narrower than claimed; `PatchReplace` swaps one model; a B side can stop early. | **Accept with change** | Checked: the cited test is one CPU denoise case within one level. The reviewer missed two further tests against a job (Low light, Reflections, within two levels); none compares a fix followed by an upscaler with a job. 4.2 marks incomplete sides and adds the missing tests. Changed: real jobs on a whole-photo subset check that crop rankings transfer; they do not replace crops as the label source (6.4). |
| 7 | High. The GPU estimate is arithmetic on unmeasured inputs; CIDNet has no `relative_time`; Same size, 2× and 3× need explicit policies. | **Accept** | Checked: `cidnet_lowlight` has no `relative_time`. Section 13 says so plainly and stratifies the pilot; 6.2 gives Same size the same λ; 3× is `Not measured`; back ends must agree in ranking, not bits (6.4). |
| 8 | High. Cancellation, cache identity and batch admission need explicit outcomes; separate ONNX inputs; tolerances across platforms. | **Accept** | Checked: `admit_jobs` is one transaction per call (`database.rs:617`), so grouped calls are not atomic; a batch of ten views of two sizes was an error in the draft. 8.2 (generation, identity, three terminal answers), 8.3 (grants, memory cache), 5.3 and 5.4; batches deferred with the admission condition (4.4). |
| 9 | High. Rights need a manifest per artifact; the export guard cannot certify the proposed data mix; `presetMayPick` does not check redistribution. | **Accept** | Checked: `provenance.py` lists only lucid sets and four warm starts; `rightsAllowPreset` tests `commercial_use_allowed` only. Sections 9 and 11. |
| 10 | Medium. A smaller Labs release tests the product sooner; false precision in "JPEG quality about 60"; "In use" for mere equality; one fix; rules against a small CNN on the same gate; defer heads, offers, the persistent cache, batches; YuNet can download on first use. | **Accept with change** | Checked: `_detector_model_path` downloads when allowed. Sections 3, 4.1, 5.3. Changed: two-fix plans are still run in the first search and reported, so stage B starts from data; they are not offered. |

Nothing was rejected. The three "with change" verdicts narrow a recommendation; they do not
reverse it.

## 15. Open questions for the owner

| # | Question | My pick | Sol's view |
| --- | --- | --- | --- |
| 1 | **The words.** "Autopilot" is Topaz's name for this. | No product name in the window: `Found` and `Suggested`, the setting `Suggestions`. | The same, with uncertainty shown and clear action labels. |
| 2 | **Normal.** A third Quality for everyone, or stay with Quick and Best? | Quick and Best for Labs. Normal only if the final catalog has three clearly different upscaler classes. | The same. |
| 3 | **Fast own fix models** for noise and JPEG before autopilot, so Quick has fixes it can afford (C9)? | Changed after the review: pilot one for JPEG and web damage, and make it a prerequisite only if Quick turns out to suggest too little with the final catalog. | That. |
| 4 | **The default.** Check every opened photo, or on a click? | On a click for Labs; every photo only after cold and warm times and contention are measured. | The same. |
| 5 | **May `Use` change Content and the upscaler,** or only fixes and strength? | Changed after the review: fixes and strength only in the first release; the upscaler in stage C; Content stays the user's until then. Never Size. | Fixes and strength first, routing later, Content user-controlled in v1. |
| 6 | **Many photos.** Offer `Each photo its own plan`? | Single photo first; per-photo plans in stage D, once confirmation and one-step admission work. | The same. |
| 7 | **Offers** for black-and-white, reflections and dust? | Deferred to stage C; then as sentences behind `?`, never in the suggestion. | Defer. |
| 8 | **The real set.** May your own photos be used for validation (they stay on ddp and the Mac)? About three hours for ladders and labels, plus the blind sittings? | Yes if you agree; the hours are a pilot budget. A second rater for the leaving-Labs gate would help. | Explicit consent, local only, a pilot budget, and reserved independent review capacity. |
| 9 | **Pretrained weights in a shipped file.** | From scratch for the first release. DINOv2-small later only if kind of picture needs it. No ImageNet checkpoint without clearance of the exact file. | The same: DINOv2 is eligible if its provenance is acceptable and it earns its run time. |
| 10 | **Fix order.** May `DEFAULT_FIX_ORDER` change for everyone if another order measures better? | Keep today's order. Measure in stage B; change only on end-to-end evidence over mixed defects and the existing workflows. | The same. |
| 11 | **The judges.** | A-FINE for independent reporting only, where its terms allow; TOPIQ left out until you have decided on its licence. Neither makes the table. | The same. |
| 12 | **What comes after Labs.** | Let the Labs failure cases set the order of stages B to F. A learned planner only if the table leaves measurable gain unused. | The same. |
