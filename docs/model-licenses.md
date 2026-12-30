# Model licenses and provenance

The LocalSR desktop app is under the GNU AGPL v3 only, with the section 7 terms in
[LICENSE-EXCEPTIONS](../LICENSE-EXCEPTIONS), among them the permission to ship the NVIDIA, Intel,
Microsoft and AMD GPU runtimes under their own terms (`mobile/` and `integrations/` are MIT).
Models are not part of LocalSR and keep their authors' licences: the desktop app does not bundle or
relicense model weights. The catalog
offers pinned upstream downloads only where the repository records a defensible checkpoint path;
otherwise it accepts an exact user-supplied file after size and SHA-256 verification.

Desktop model runtimes use edition-specific Torch locks. The runtime licenses and the
CUDA CCCL build dependency are listed in [Third-party notices](../THIRD_PARTY_NOTICES.md).

## Bundled desktop font

Atkinson Hyperlegible Next is copyright 2020–2024 The Atkinson Hyperlegible Next Project
Authors (Braille Institute of America, Inc.) under the SIL Open Font License 1.1.
The desktop bundles the variable WOFF2 and license text from
[upstream revision `7925f50f649b3813257faf2f4c0b381011f434f1`](https://github.com/googlefonts/atkinson-hyperlegible-next/tree/7925f50f649b3813257faf2f4c0b381011f434f1)
(version 2.001).

| Bundled file in `desktop/src/assets/fonts/` | Bytes | SHA-256 |
| --- | ---: | --- |
| `AtkinsonHyperlegibleNext[wght].woff2` | 48,188 | `abde1ad5cf78b9ac575ef90d991f2e9101eb0b3b6668bde9a00e2e1e27d99afd` |
| `AtkinsonHyperlegibleNext-OFL.txt` | 4,431 | `aca6a428580965d2297d1b718042dd427c2a9443ece3b0d02d758e161e0c4030` |

## Detector and restoration checkpoints

### Face Landmarker bundle (`face_landmarker_bundle`)

Finds and aligns the faces that Faces restores: a BlazeFace short-range detector and the
478-point face mesh, both inside one zip that is read in place (no extraction, no conversion).

- Exact upstream asset: `face_landmarker.task` from Google's pinned
  [`float16/1`](https://storage.googleapis.com/mediapipe-models/face_landmarker/face_landmarker/float16/1/face_landmarker.task)
  path, 3,758,596 bytes, SHA-256 `64184e229b263107bc2b804c6625db1341ff2bb731874b0bcc2fe6544e0bc9ff`.
  Inside: `face_detector.tflite` (229,746 bytes, SHA-256
  `b4578f35940bf5a1a655214a1cce5cab13eba73c1297cd78e1a04c2380b0152f`) and
  `face_landmarks_detector.tflite` (2,553,590 bytes, SHA-256
  `c7d54204ce0448474c7f3fa9af494787c0965cbdd6f20fc72867e43046bd43d5`); the bundle's blendshape
  network is not used.
- Licence: Apache-2.0 on the model cards of the
  [BlazeFace short-range detector](https://storage.googleapis.com/mediapipe-assets/MediaPipe%20BlazeFace%20Model%20Card%20(Short%20Range).pdf)
  ("Licensed under Apache License, Version 2.0") and the
  [Face Mesh V2](https://storage.googleapis.com/mediapipe-assets/Model%20Card%20MediaPipe%20Face%20Mesh%20V2.pdf)
  mesh, which is the network in the bundle (it lists the 478 points).
- Training data, as the model cards state it: images captured with smartphone cameras in a
  mobile AR application, "consented images of people", from a diverse set of front- and back-facing
  cameras, with 17 geographic subregions evaluated. No third-party face dataset is named.
- Runtime: OpenCV's `cv2.dnn` reads the two TFLite networks (OpenCV 4.9 and later), which the
  engine already ships; the pre- and post-processing (anchors, box decoding, the rotated crop, the
  projection of the mesh) is LocalSR's own implementation of the published contract
  (`core/faces/landmarks.py`). No MediaPipe wheel is installed.
- Replaces: the YuNet detector (OpenCV Zoo, MIT) that earlier builds fetched. YuNet's weights are
  trained on WIDER FACE, whose images are Flickr photographs under non-commercial terms
  (the dataset card lists CC BY-NC-ND 4.0), so its training-data rights are not clear.
- Policy: a detector, not a selectable model. It is downloaded on first use through the same
  HTTPS, size, digest and atomic-install checks as catalog models.

### PP-OCRv4 text detector (`ppocrv4_text_detector`)

- Exact upstream asset: `PP-OCRv4/ch_PP-OCRv4_det_infer.onnx` from
  [SWHL/RapidOCR](https://huggingface.co/SWHL/RapidOCR) on Hugging Face, pinned to revision
  `1cfba2e90fc938db55889873735088de210cc173`. It is PaddleOCR's PP-OCRv4 mobile DBNet text
  detector converted to ONNX by the RapidOCR project.
- Size: `4,745,517` bytes.
- SHA-256: `d2a7720d45a54257208b1e13e36a8479894cb74155a5efe29462512d42f49da9`.
- Code/checkpoint terms: the repository's model card states `license: apache-2.0`, and
  [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR), whose model this is, is Apache-2.0
  (GitHub licence field read 2026-11-30). The OpenCV Zoo hosts the PP-OCRv3 detector with an Apache-2.0
  LICENSE file in its directory, but not the v4 one; v4 was chosen because it found small lettering
  better in our measurement.
- Training data: PaddleOCR trains on its own sets and public text datasets (ICDAR-type sets) that its
  repository does not list per model, so the data terms are not verified here. The weights are
  distributed under Apache-2.0 by their authors; the open point is recorded, as for the other
  weights whose data is not enumerated.
- Policy: this is a detector, not a selectable model. The Text step fetches it on first use through the
  same HTTPS, size, digest and atomic-install checks as catalog models. The post-processing that turns its
  probability map into boxes is our own implementation of the published DB algorithm; no PaddleOCR or
  RapidOCR code is copied. Development measurements used PaddleOCR's recogniser through the
  Apache-2.0 `rapidocr_onnxruntime` package as a metric only; no recogniser is shipped.

### Real-ESRGAN ×2 (`realesrgan_x2plus`)

- Exact upstream asset: `RealESRGAN_x2plus.pth`, official
  [Real-ESRGAN `v0.2.1` release](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.1).
- Size: `67,061,725` bytes.
- SHA-256: `49fafd45f8fd7aa8d31ab2a22d14d91b536c34494a5cfe31eb5d89c2fa266abb`.
- Code/project terms: [BSD-3-Clause in the official repository](https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE).
- Weight evidence: the official release explicitly introduces and distributes the named model;
  there are no separate asset terms on that release. LocalSR therefore applies the repository's
  project license to this official project asset, preserves attribution, and does not mirror it.
- Selection evidence: the 67,061,725-byte asset was downloaded from that release, verified against
  the catalog digest, loaded by the release's Spandrel version as `ESRGAN`, and produced a finite
  32×32 result from a 16×16 input at native 2× scale. ArtCNN, SeemoRe, and Real-CUGAN were not added
  to this intentionally small catalog because this release did not establish all three of an exact
  permissively licensed upstream checkpoint, a pinned digest, and a passing current-Spandrel load
  test for them. This is a release-scope decision, not a claim that those projects are unsuitable.

### FBCNN Color (`fbcnn_color`)

- Exact upstream asset: `fbcnn_color.pth`, official
  [FBCNN `v1.0` model-zoo release](https://github.com/jiaxi-jiang/FBCNN/releases/tag/v1.0).
- Size: `287,755,111` bytes.
- SHA-256: `8b0e4ef23d59cf7ac934a342cb31a17619e4fa4a0b3374a9d78c5174312387e8`.
- Code/project terms: [Apache-2.0](https://github.com/jiaxi-jiang/FBCNN/blob/main/LICENSE); the
  official README states that the project is released under Apache-2.0.
- Weight evidence: the same official project publishes the exact file as a pretrained FBCNN model
  and gives no separate asset terms. LocalSR treats it as part of that Apache-2.0 project release,
  preserves notice/provenance, and does not mirror it.
- Compatibility evidence: the 287,755,111-byte asset was downloaded from the official release,
  verified against the catalog digest, loaded by Spandrel as `FBCNN`, and produced a finite 16×16
  restoration result from a 16×16 input. LocalSR uses the checkpoint's own blind quality-factor
  prediction and does not invent a model strength control.

### Real-ESRGAN ×4 (`realesrgan_x4plus`) and ×4 Anime 6B (`realesrgan_x4plus_anime_6b`)

- Exact upstream assets: `RealESRGAN_x4plus.pth` from the official
  [Real-ESRGAN `v0.1.0` release](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.1.0)
  and `RealESRGAN_x4plus_anime_6B.pth` from the
  [`v0.2.2.4` release](https://github.com/xinntao/Real-ESRGAN/releases/tag/v0.2.2.4).
- Sizes: `67,040,989` and `17,938,799` bytes.
- SHA-256: `4fa0d38905f75ac06eb49a7951b426670021be3018265fd191d2125df9d682f1` and
  `f872d837d3c90ed2e05227bed711af5671a6fd1c9f7d7e91c911a61f155e99da`.
- Code/project terms: [BSD-3-Clause](https://github.com/xinntao/Real-ESRGAN/blob/master/LICENSE),
  the same route already accepted for the official ×2 asset above; the releases distribute the
  named files with no separate asset terms.
- Selection evidence (15 September 2026): both assets were downloaded from those releases,
  hashed, loaded by Spandrel 0.4.2 as `ESRGAN` (16.7M and 4.5M parameters) and produced finite
  256×256 output from a 64×64 input on CPU.

### SwinIR-M real-world ×4 (`swinir_m_real_x4_gan`)

- Exact upstream asset: `003_realSR_BSRGAN_DFO_s64w8_SwinIR-M_x4_GAN.pth` from the official
  [SwinIR `v0.0` model release](https://github.com/JingyunLiang/SwinIR/releases/tag/v0.0).
- Size: `67,129,861` bytes.
- SHA-256: `b9afb61e65e04eb7f8aba5095d070bbe9af28df76acd0c9405aeb33b814bcfc6`.
- Code/project terms: [Apache-2.0](https://github.com/JingyunLiang/SwinIR/blob/main/LICENSE);
  the official repository publishes the pretrained models in that release with no separate terms.
- Selection evidence (15 September 2026): downloaded from that release, hashed, loaded by Spandrel
  0.4.2 as `SwinIR` (11.7M parameters), finite 256×256 output from 64×64 on CPU.

### SCUNet colour, real-image PSNR (`scunet_color_real_psnr`)

- Exact upstream asset: `scunet_color_real_psnr.pth`, published by the SCUNet author in the
  [KAIR `v1.0` model release](https://github.com/cszn/KAIR/releases/tag/v1.0) that the
  [SCUNet README](https://github.com/cszn/SCUNet) links as the download location.
- Size: `71,982,841` bytes.
- SHA-256: `fa78899ba2caec9d235a900e91d96c689da71c42029230c2028b00f09f809c2e`.
- Code/project terms: SCUNet is [Apache-2.0](https://github.com/cszn/SCUNet/blob/main/LICENSE);
  the hosting KAIR repository is MIT. Both are permissive and by the same author; LocalSR records
  Apache-2.0 for the model and preserves attribution.
- Selection evidence (15 September 2026): downloaded from that release, hashed, loaded by Spandrel
  0.4.2 as `SCUNet` (17.9M parameters), finite 64×64 output at native 1× on CPU. The GAN variant
  was not added: same license and size, but it invents texture and duplicates the slot.

### LocalSR Faces (`localsr_faces_x1`)

Restores the faces of a photo for the Faces step: each face is aligned to a 512 px square, restored
and pasted back as the change only.

- File: `localsr_faces_x1.safetensors` (`faces_a_nafnet32_s1.safetensors`, NAFNet width 32,
  17,111,907 parameters, 40,000 training steps, pretrained from pilot A), `68,510,420` bytes,
  SHA-256 `bd27f3bc34bd04a9b8b15435e4530947aa201ac8481cd131f0696ec71b689527`, published in
  [`HerRei/localsr-app-models` `v1`](https://github.com/HerRei/localsr-app-models/releases/tag/v1).
- Weights and licence: [PolyForm Shield License 1.0.0](https://github.com/HerRei/localsr-app-models/blob/main/LICENSE)
  with the media output clarifications and required notice in
  [`NOTICE.md`](https://github.com/HerRei/localsr-app-models/blob/main/NOTICE.md) (commercial rights
  in user photos and videos processed through LocalSR are unrestricted; competing apps, plugins,
  hosted APIs, and model distillation are not permitted). The NAFNet architecture code is MIT.
- Training data: public-domain photographs of long-dead sitters (`pd-v1`, 50 % weight) and synthetic
  faces generated with Z-Image-Turbo (Apache-2.0, `synth-v1`, 50 % weight); no FFHQ, CelebA or
  other face dataset with research-only terms, and no face-recognition model. DINOv2 ViT-S/14
  (Apache-2.0, trained on LVD-142M) was a training loss only and is not part of the weights.
- Evaluation and measurements: `Notes/070-work/faces/s1` (blind test 24:5 against pilot A; strength
  sweep across 0.5–1.0 setting the default strength to 0.7; peak MPS driver memory 3,171 MiB /
  3.33 GB at batch 4 and 1,123 MiB / 1.18 GB at batch 1, median MPS fp32 time 0.25 s at batch 1
  and 0.83 s at batch 4).

### HAT-S Face and HAT-L Face (removed in 0.7.0)

`hat_s_x4_face` and `hat_l_x4_face` were face-tuned HAT checkpoints made by a private fine-tune.
The HAT code is Apache-2.0, but no independent right to the checkpoints or their training data was
ever established, so they are no longer in the catalog: not listed, not downloaded, not paired with
a stock HAT model. A copy a user downloaded earlier stays on disk untouched, and LocalSR ignores
it. The Faces step uses LocalSR's own face model (`localsr_faces_x1`) instead.

RestoreFormer was considered for this role, but no exact checkpoint with independently verified
redistribution and training-data terms was established for this release. It is therefore not in the
trusted auto-download catalog. This avoids presenting source-code licensing as if it also proved
checkpoint rights.

### HAT-S ×4 and HAT-L ×4 ImageNet (`hat_s_x4`, `hat_l_x4_imagenet`)

- Official checkpoints: `HAT-S_SRx4.pth` and `HAT-L_SRx4_ImageNet-pretrain.pth` from the
  XPixel Group's [HAT repository](https://github.com/XPixelGroup/HAT), which publishes them in
  a Google Drive folder that cannot serve pinned, scriptable downloads.
- Download route: an unchanged copy in the Hugging Face repository
  [`jaideepsingh/upscale_models`](https://huggingface.co/jaideepsingh/upscale_models), pinned to
  commit `867e7c0ad519aba5d36b5bb4ef4a4a91781914c4`. The mirror is not the author's release; the
  pin and the digest check are what make it trustworthy.
- Sizes: `81,089,561` and `165,774,123` bytes.
- SHA-256: `a92f81bd2c0c1aaa371a6e4d6cac69e749fde2e36196885ee47a4a3667542c9a` and
  `5992bd38522f2b8faf11ea4bd8ee08de92465bb66892166576999afc36d60043`. Both match the size and
  digest [OpenModelDB](https://openmodeldb.info/) records for the official Google Drive files
  (checked 17 September 2026), so the mirrored bytes are the official checkpoints.
- Terms: [Apache-2.0](https://github.com/XPixelGroup/HAT/blob/main/LICENSE); the official
  repository publishes the pretrained models with no separate asset terms.

### LocalSR Photo S and Photo M by Hermes Reisner (`localsr_quick_x4_v1`, `localsr_best_x4_v1`)

- Exact upstream assets: `4xLocalSRPhoto_PULSE-64x8.safetensors` and `4xLocalSRPhoto_PULSE-96x12.safetensors`
  from LocalSR's own [localsr-models `v1` release](https://github.com/HerRei/localsr-models/releases/tag/v1).
- Sizes: `2,479,832` and `8,142,696` bytes.
- SHA-256: `73e4b540753cbe8ba2897cef2c6c3e8e51436835fa6c67217a997c3e1b13ea17` and
  `5446207377284658a3c306dd5eac0aa2662f4f9344ee10f59ea3ab4ec67c18c1`.
- Weights: [CC BY 4.0](https://github.com/HerRei/localsr-models/blob/main/LICENSE-WEIGHTS); commercial use
  allowed with attribution: *LocalSR models by Hermes Reisner
  (https://github.com/HerRei/localsr-models), CC BY 4.0*. The PULSE code is MIT
  ([LICENSE](https://github.com/HerRei/localsr-models/blob/main/LICENSE)).
- Training data: Philip Hofmann's
  [`lucid-cc0-v2-hc`](https://huggingface.co/datasets/Phips/lucid-cc0-v2-hc) (CC0 photographs from
  pxhere); nothing else was used for training. DINOv2 (Apache-2.0) was used as a training loss only
  and is not part of the weights.
- Architecture: independent MIT reimplementation of Philip Hofmann's
  [PULSE](https://huggingface.co/Phips/PULSE) specification (`src/localsr/image_models/pulse/NOTICE.md`).
  The weights come from LocalSR's own training runs, not Philip Hofmann's checkpoints.

### LocalSR Anime S, Illustration S, Film S/M, and Old Video S/M by Hermes Reisner (`localsr_anime_x4_v1`, `localsr_illustration_x4_v1`, `localsr_film_x4_v1`, `localsr_film_m_x4_v1`, `localsr_old_video_x4_v1`, `localsr_old_video_m_x4_v1`)

- Published assets in [`HerRei/localsr-models` `v2`](https://github.com/HerRei/localsr-models/releases/tag/v2):
  - `4xLocalSRAnime_PULSE-64x8.safetensors`: `2,480,144` bytes, SHA-256 `ed1e2362b26ac17daa45fcf38b4dbe6681140692eace712e0a0e32debc62212a`.
  - `4xLocalSRIllustration_PULSE-64x8.safetensors`: `2,480,120` bytes, SHA-256 `841e1355950dee94b32d2bd1eb1d43e424f95f14ab4ce368987a6114b2d3630a`.
- Staged candidates, not offered in 0.7.0: they join the catalog once `LOCALSR_VINTAGE_MODELS_RELEASE` names their release, after their blind tests (`HELD_VINTAGE_MODELS` in `src/localsr/core/model_catalog.py`). Until then Film and Old video content use the photo models:
  - `4xLocalSRFilm_PULSE-64x8.safetensors`: `2,479,984` bytes, SHA-256 `6a0a4145cf8fc4019f00b66fa5d652cec2183cdaf025ea4172375167b944308b`.
  - `4xLocalSRFilm_PULSE-96x12.safetensors`: `8,142,824` bytes, SHA-256 `787244c8102a71bfd7100b3f0a3273cdcccdabb73a8f97ffd6ea5264775c12ec`.
  - `4xLocalSROldVideo_PULSE-64x8.safetensors`: `2,480,016` bytes, SHA-256 `decd03429f6993dc746f7ab1a4db0089f6642de14482ba59739742ae10fa0ea1`.
  - `4xLocalSROldVideo_PULSE-96x12.safetensors`: `8,142,856` bytes, SHA-256 `f3a6c907a5db96b94a91f0135efa8885b104e4ddc708e0d18a5c87e79a0f8250`.
- Weights: [CC BY 4.0](https://github.com/HerRei/localsr-models/blob/main/LICENSE-WEIGHTS); commercial use allowed with attribution: *LocalSR models by Hermes Reisner (https://github.com/HerRei/localsr-models), CC BY 4.0*.
- Training data: Film S/M and Old Video S/M were trained exclusively on CC0 `lucid-cc0-v2-hc-512` photographs with domain-specific film and analog/SD video degradations (`cc0_only: true`). Illustration S was trained only on CC0/PD art (`illus-v1`, 28,141 tiles: Openclipart, Cleveland Museum of Art, Met Museum Open Access, PD12M art, Nina Paley, OpenGameArt). Anime S was trained on CC0/PD art plus CC BY animation frames (`anime-v1`, 19,179 tiles: Blender Open Movies CC BY 3.0/4.0 and Morevna Project CC BY 3.0).

### LocalSR Photo Check v2 (`localsr_diagnosis_v2`)

- Exact asset: `localsr_diagnosis_v2.onnx` (1,713,541 parameters, opset 17, fp32), `6,958,397`
  bytes, SHA-256 `6dc4be40432b1f9f165e893b3f3981bdd5571f092225330e9e983ac3663f4d69`, published in
  [`HerRei/localsr-app-models` `v1`](https://github.com/HerRei/localsr-app-models/releases/tag/v1).
- Weights: [PolyForm Shield License 1.0.0](https://github.com/HerRei/localsr-app-models/blob/main/LICENSE)
  with the media output clarifications and required notice in
  [`NOTICE.md`](https://github.com/HerRei/localsr-app-models/blob/main/NOTICE.md).
- Training data: `Phips/lucid-cc0-v2-hc` CC0 photographs with simulated ISP noise and
  JPEG/WebP/HEIC/AVIF compression (`cc0_only: true`, no pretrained weights, no upstream checkpoints,
  no loss networks), calibrated in `src/localsr/core/diagnosis_calibration.json`.
- Use in LocalSR: runs on CPU via ONNX Runtime (`CPUExecutionProvider`) across nine native-pixel
  crops alongside pixel/table rules for Suggestions.

### SPAN NomosUni and RealPLKSR Denoise (`span_photo_x4`, `denoise_realplksr_1x`)

- Exact assets: `4xNomosUni_span_multijpg.pth` and `1xDeNoise_realplksr_otf.pth` from Philip
  Hofmann's own [models releases](https://github.com/Phhofm/models/releases) on GitHub.
- Sizes: `4,546,346` and `29,559,554` bytes.
- SHA-256: `3a9037c36de90e7825c030176c8e193dfd7897ef4b5df91b8bdc59ffb6ab65ca` and
  `f4774fbe13ceaa9df390343c2baaa980061458ef27292fa6aca6740d87608a8e`.
- Terms: CC BY 4.0. The NomosUni release states "License: CC BY 4.0". The Denoise release writes
  "CC-BY-0.4", and the author's
  [Hugging Face card](https://huggingface.co/Phips/1xDeNoise_realplksr_otf) for the same model
  declares `cc-by-4.0`, which LocalSR records.
- Training-data provenance: [NomosUni](https://openmodeldb.info/models/4x-NomosUni-span-multijpg)
  identifies `nomos_uni`; its constituent image permissions have not been verified here.

### NAFNet SIDD and GoPro (`nafnet_sidd_width64`, `nafnet_gopro_deblur`)

- Official checkpoints: `NAFNet-SIDD-width64.pth` and `NAFNet-GoPro-width64.pth` from
  [megvii-research/NAFNet](https://github.com/megvii-research/NAFNet) (MIT), which links them on
  Google Drive and Baidu.
- SIDD route: the Hugging Face Space
  [`chuxiaojie/NAFNet`](https://huggingface.co/spaces/chuxiaojie/NAFNet) run by co-author Xiaojie
  Chu, pinned to commit `5964ed4955416df99210106b708e4a2df9e9eca0`; `464,154,961` bytes,
  SHA-256 `cd685efaae01f7c4e9951f2deab05780079c8eb1e49ed664b72f6db04dabb445`.
- GoPro route: the third-party Hugging Face mirror
  [`mikestealth/nafnet-models`](https://huggingface.co/mikestealth/nafnet-models), pinned to commit
  `9526c38b626f6e8ca0c02e4a282859ac84d240a2`; `271,778,961` bytes, SHA-256
  `329d3ab4077b8d6b7ff61de376e483714667960bf85be027bf4335cda701196f`. No official digest exists to
  compare against. The mirror's `NAFNet-REDS-width64.pth` is byte-identical to the co-author's copy,
  which suggests unchanged files, but that is supporting evidence, not proof. A direct copy from the
  official Drive folder should replace this route when one can be pinned.

### NAFNet REDS (`nafnet_reds_deblur`)

- Checkpoint: `NAFNet-REDS-width64.pth` from
  [megvii-research/NAFNet](https://github.com/megvii-research/NAFNet) (MIT), the video-deblurring
  checkpoint of the same family as the GoPro one above. LocalSR downloads the copy that Qualcomm
  hosts for its AI Hub model
  [NAFNet-DeBlur](https://huggingface.co/qualcomm/NAFNet-DeBlur) (its card says "Model
  checkpoint: NAFNet-REDS-width64", licence MIT, and its LICENSE file points to the NAFNet
  repository's MIT licence; Qualcomm's own export code is BSD-3-Clause and is not used here):
  `https://qaihub-public-assets.s3.us-west-2.amazonaws.com/qai-hub-models/models/nafnet_deblur/v1/NAFNet-REDS-width64.pth`.
- Size and SHA-256: `271,756,689` bytes,
  `175fe8b3cdf3abedfbc87769779c3d9f491e05bb2e73ea9d627883f90a4b2df3`. Checked on 2026-11-30: the
  Qualcomm copy is byte-identical to `NAFNet-REDS-width64.pth` in the third-party mirror
  [`mikestealth/nafnet-models`](https://huggingface.co/mikestealth/nafnet-models) (commit
  `9526c38b626f6e8ca0c02e4a282859ac84d240a2`, the one the GoPro file comes from), so unlike the
  GoPro file this one has a source run by a company that states the licence.
- Training data: REDS (Nah et al., NTIRE 2019), which its
  [page](https://seungjunnah.github.io/Datasets/reds.html) releases under CC BY 4.0. Nothing here
  is non-commercial.
- Measured against the GoPro checkpoint in the 13 Dec 2026 GD-3 photo restoration benchmark:
  GoPro wins on straight motion blur (motion 9 px LPIPS 0.221 vs REDS 0.320, where REDS is no
  better than the input on average); strong defocus (r=6) is REDS's only win. On sharp photos
  REDS degrades LPIPS by +0.125, refuses 5 of 37 photos, and left a tile seam on a clean astro
  photo. GoPro is the default Blur model; REDS stays selectable for strong defocus.

### NomosWebPhoto and HFA2k (`realplksr_nomoswebphoto_x4`, `realplksr_hfa2k_anime_x4`)

Both are by Philip Hofmann (Phips / Phhofm), who declares them under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) on the
[NomosWebPhoto](https://huggingface.co/Phips/4xNomosWebPhoto_RealPLKSR) and
[HFA2k](https://huggingface.co/Phips/4xHFA2k_ludvae_realplksr_dysample) model cards; his
[models README](https://github.com/Phhofm/models#models) welcomes application downloads.
LocalSR downloads the author's unchanged checkpoint files with the same size and SHA-256
verification as every other model, credits the author and links the source and license in the
app. HFA2k's `.pth` hash matches the catalog, and all 340 NomosWebPhoto tensors match the
author's licensed conversion. CC BY 4.0 permits sharing and commercial use with attribution and
retained notices; it does not imply the author's endorsement of LocalSR.

The [NomosWebPhoto card](https://huggingface.co/Phips/4xNomosWebPhoto_RealPLKSR)
identifies Nomos-v2 as training data. The [dataset publisher](https://github.com/neosr-project/neosr#-datasets)
describes the Nomos series as drawn from multiple sources, including datasets with
different terms, but does not provide a per-image licence manifest there. The
checkpoint licence above is verified; clearance of every training image is not.

### DAT2 BHI Real and RealWebPhoto v4 (`bhi_dat2_real_x4`, `realwebphoto_v4_dat2_x4`)

- Exact assets: `4xBHI_dat2_real.pth` and `4xRealWebPhoto_v4_dat2.pth` from Philip Hofmann's own
  [models releases](https://github.com/Phhofm/models/releases) on GitHub, both re-downloaded and
  hashed on 2026-11-08.
- Sizes: `140,196,334` and `140,299,118` bytes.
- SHA-256: `14d85e754935332e289d04ab9c29ca2ebaf33dcc8ead4a637d92fe3fbbaaa0b0` and
  `9b82f8f60826e59b9d2e56a6e6ad9a842b84d57a9ec5ed7377bf120032b2c4c9`.
- Terms: CC BY 4.0, declared on both GitHub releases and on the author's Hugging Face cards
  ([BHI Real](https://huggingface.co/Phips/4xBHI_dat2_real),
  [RealWebPhoto v4](https://huggingface.co/Phips/4xRealWebPhoto_v4_dat2)). The DAT architecture
  is Apache-2.0 ([zhengchen1999/DAT](https://github.com/zhengchen1999/DAT)).
- Training data, recorded because it differs between the two: RealWebPhoto v4 was trained on
  Nomos8k (stock photos). BHI Real was trained on the author's
  [BHI set](https://huggingface.co/datasets/Phips/BHI), filtered tiles from thirteen sources
  including FFHQ (whose dataset terms are CC BY-NC-SA 4.0, with images under mixed licences),
  ImageNet, DF2K, COCO and iNaturalist 2019. As for the other checkpoints in this catalogue, which
  include models trained on DF2K and ImageNet, LocalSR follows the license the author grants for
  the weights and lists the training data here.

Both are library models: no preset picks them on its own (`preset_eligible=False`), because
they take about ten times as long as Best. A model pinned to Best by the user is still used.

### WinkyUpscaler V2 Fast and Detailed by Luca Castelli (`winky_v2_fast_x4`, `winky_v2_detailed_x4`)

- Attribution: **WinkyUpscaler 2 by Luca Castelli / getwinky.me** (Copyright 2026 Luca Castelli,
  `zyromay` / [Winky](https://getwinky.me),
  [github.com/zyromay/Winky](https://github.com/zyromay/Winky)).
- Exact upstream assets (official full-FP32 fused `.safetensors` release, hosted unchanged in
  [`HerRei/localsr-models` `winky-v2.0`](https://github.com/HerRei/localsr-models/releases/tag/winky-v2.0)):
  - `WinkyUpscaler2-Fast_x4.safetensors` (`f128x7fine`: `dim=128`, 7 trunk blocks, `detail=32`,
    fine tail `(16, 8)`, 1,615,995 parameters): `6,472,940` bytes, SHA-256
    `880dd0468dc697d01b96ba21b0956f4e19c5cf4b700640b698bdfc35bb89689f` (companion dynamic FP32
    ONNX `WinkyUpscaler2-Fast_x4_dynamic.onnx`: `6,491,454` bytes, SHA-256
    `cb4e1763405fd6eab7cefb734814badb68733643ee656f69d7791e03a8a79479`).
  - `WinkyUpscaler2-Detailed_x4.safetensors` (`g192fine`: `dim=192`, 20 trunk blocks, `detail=64`,
    fine tail `(32, 16)`, 10,210,739 parameters): `40,866,972` bytes, SHA-256
    `fca51d75519d6b6650bdc26cc549805d29e6c6a1a63ad9909a53a052c814b231` (companion dynamic FP32
    ONNX `WinkyUpscaler2-Detailed_x4_dynamic.onnx`: `40,904,534` bytes, SHA-256
    `e971b4d5b189054df60dd7ee37850a4f6739a61c091d8418158fdd240eaf86cf`).
- Code and checkpoint terms: [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) across both
  the `WinkyNet` reference architecture (`winkynet.py`) and the `WinkyUpscaler 2` weights
  (`LICENSE` in the official release archive: `Copyright 2026 Luca Castelli (zyromay / Winky —
  https://getwinky.me)`).
- Training data, as documented in the official `WinkyUpscaler 2` `README.md`: trained from scratch
  strictly on **PD12M** (Spawning, CC0 and Public Domain Mark photographs only; ~77,000 lossless
  640×640 crops across faces 36%, general scenes 26%, real text 14% and bokeh 10%, with
  AI-generated images excluded) plus 12,000 synthetic lettering crops (14%) rendered with ~280 SIL
  Open Font License 1.1 fonts. Stage 2 perceptual training used DINOv2 (Apache-2.0), VGG
  (BSD-3-Clause) and DISTS (MIT) strictly as training-only losses; none of those loss networks
  ship in the exported weights.
- Both models are selectable library upscalers (`preset_eligible=False`, recommended halo `32` for
  Fast and `48` for Detailed) so existing Quick and Best preset choices remain unchanged.

### ESRGAN HFA2k (`esrgan_hfa2k_x4`)

- Exact asset: `4xHFA2k.pth` from Philip Hofmann's
  [`4xHFA2k` GitHub release](https://github.com/Phhofm/models/releases/tag/4xHFA2k)
  (also indexed on [OpenModelDB](https://openmodeldb.info/models/4x-HFA2k)).
- Size: `33,676,982` bytes.
- SHA-256: `74fa66be8d316a7db40292e9c1dd13ffced8e838bd4351284dc0d7422e1a0743`.
- Terms: [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), declared directly in both the
  GitHub release notes (`License: CC BY 4.0`) and the OpenModelDB entry (`CC-BY-4.0`). The RRDBNet
  (ESRGAN) base checkpoint is `RealESRGAN_x4plus.pth` (BSD-3-Clause).
- Selection evidence (23 November 2026): downloaded from that release, hashed, loaded by Spandrel
  0.4.2 as `ESRGAN`, and evaluated on MPS against the synthetic illustration suite
  (`tests/fixtures/illustration/`): mean colour error `0.71` / `0.74` CIEDE2000 (PNG / JPEG q75),
  saturation change `+0.20%` / `+0.05%` (HSV) and `-0.28%` / `+0.17%` (Lab), and `100%` QR module
  correctness from 1 to 6 px/module.

### BiRefNet (`birefnet_general`)

- Source: [ZhengPeng7/BiRefNet](https://github.com/ZhengPeng7/BiRefNet), MIT code and
  [MIT weights](https://huggingface.co/ZhengPeng7/BiRefNet).
- Asset: `model.safetensors`, revision `e2bf8e4460fc8fa32bba5ea4d94b3233d367b0e4`,
  saved as `birefnet_general.safetensors`, size `444,473,596` bytes.
- SHA-256: `9ab37426bf4de0567af6b5d21b16151357149139362e6e8992021b8ce356a154`.
- The inference code and license notice are in `src/localsr/image_models/birefnet/NOTICE.md`.
  The developer-only photo step computes an alpha matte and permits commercial use.

### MI-GAN (`migan`)

- Source: [Picsart-AI-Research/MI-GAN](https://github.com/Picsart-AI-Research/MI-GAN), weights under
  its [LICENSE-WEIGHTS](https://github.com/Picsart-AI-Research/MI-GAN/blob/main/LICENSE-WEIGHTS)
  (MIT, copyright 2024 Picsart AI Research). The ONNX pipeline is the first author's conversion
  in [andraniksargsyan/migan](https://huggingface.co/andraniksargsyan/migan) (model card: MIT).
- Asset: `migan_pipeline_v2.onnx` (MI-GAN-512-Places2 pipeline), revision
  `1538c135034b8cfe7a8472f34d09c8a5a45b17a7`, size `28,079,181` bytes.
- SHA-256: `6f1f3530a1a2324b19752018ce756088b07973cda8d7d890034ace5c8a48c40b`.
- Dust & scratches runs it on ONNX Runtime (CPU) for painted marks wider than a hairline, and
  Remove objects for its GAN fill (a window around each object reduced to 512 px); it is
  never a fix, an upscaler or a preset choice. Places2, its training set, was not re-checked.
- Remove objects' Classic fill uses no model: it is LocalSR's own implementation of the
  published exemplar fill of Wexler, Shechtman and Irani (2007) with the PatchMatch search of
  Barnes et al. (2009) (`src/localsr/core/exemplar_fill.py`); no code of another
  implementation is used.

### Dust and scratch search (no model)

- `core/dust_detect.py` is LocalSR's own classical image processing (median residual, size and shape
  rules); it has no weights, no training data and no download. Published learned scratch detectors
  were checked and not used: "Bringing Old Photos Back to Life" lists MIT for its code and
  pretrained model, but its scratch detector's training data is unreleased and a mirror of the
  weights says academic use only, so its rights cannot be established. See docs/dust-detection.md.

### HVI-CIDNet (`cidnet_lowlight`)

- Source: [Fediory/HVI-CIDNet](https://github.com/Fediory/HVI-CIDNet), code under the MIT License
  (copyright 2024 Fediory Feng); weights from
  [Fediory/HVI-CIDNet-Generalization](https://huggingface.co/Fediory/HVI-CIDNet-Generalization)
  (model card: `license: mit`). Paper: Yan, Feng et al., "HVI: A New Color Space for Low-light
  Image Enhancement" (CVPR 2025, arXiv:2502.20272).
- Asset: `model.safetensors`, revision `51481ef2546f870060c43eb6d6525399f5b3d2d3`, saved as
  `cidnet_lowlight.safetensors`, size `7,920,332` bytes.
- SHA-256: `2291407125e809cc9c0614cc2d010d21d309a66eb3da33e1ee2386a68fa05894`.
- Loaded by Spandrel 0.4.2 (architecture `HVI-CIDNet`) from the safetensors file; no pickle is
  read. The Low light step (Labs) runs it once per photo on a reduced copy; it is never a fix, an
  upscaler or a preset choice. Its training data (the generalization set of the paper's
  repository) was not re-checked.

### TreeNet and TreeNet X-Trans (`rawdenoise_treenet`, `rawdenoise_treenet_xtrans`) · Labs

| Sensor | RawForge release asset | Bytes | SHA-256 |
| --- | --- | ---: | --- |
| Bayer | `ShadowWeightedL1.onnx` | 10,073,980 | `76a07047a33dba3fa27330cec483b43bb57ecb1c1f10db8d979355ce110e34c9` |
| X-Trans | `xtrans_fixed_exposure_no_conditioning_400.onnx` | 9,996,092 | `51c47cfcda0170ebb8d83ee76b92748016cb81a85ab811ab92af1cd0e1a20f55` |

Ryan Mueller (rymuelle, the repository owner) confirmed on 2026-11-08 that the MIT licence covers exactly
these two files, answering the RedLnx developer's question in
[RawForge issue #15](https://github.com/rymuelle/RawForge/issues/15#issuecomment-6728062172)
([archived copy](https://web.archive.org/web/20261213165254/https://api.github.com/repos/rymuelle/RawForge/issues/comments/6728062172)):
“Yes, they are covered by the MIT license. Please make use of them!”

Licence: [MIT](https://github.com/rymuelle/RawForge/blob/main/LICENSE), “Copyright (c) 2025 rymuelle”.
Any copy LocalSR made (mirror, installer, converted file) would have to carry that copyright line and the
MIT permission notice.

LocalSR downloads both files directly from the author's
[`onnx_v1.0.0` release](https://github.com/rymuelle/RawForge/releases/tag/onnx_v1.0.0) and
checks their size and SHA-256. LocalSR does not redistribute them. Mirroring would need the
training-data question settled first.

TreeNet by Ryan Mueller (RawForge), MIT; trained on RawNIND (CC BY-SA 4.0)

The [RawForge README](https://github.com/rymuelle/RawForge#acknowledgments) thanks Benoit Brummer and
Christophe De Vleeschouwer for the [Raw Natural Image Noise Dataset](https://doi.org/10.14428/DVN/DEQCIM)
(RawNIND, Open Data @ UCLouvain, V1) and the authors of [NAFNet](https://doi.org/10.48550/arXiv.2208.04677).
The author's training code downloads RawNIND
([`download_rawnind.sh`](https://github.com/rymuelle/Restorer/blob/feature/mps/download_rawnind.sh)).
RawNIND's Dataverse record licenses it under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).
Its attribution and share-alike conditions apply when the dataset, or material adapted from it, is shared.
LocalSR shares neither RawNIND nor these files, and names RawNIND as a courtesy. Whether weights trained
on CC BY-SA data are adapted material is legally unsettled, so LocalSR does not mirror them.

LocalSR runs them on ONNX Runtime's CPU provider. The downloads are saved as
`treenet_denoise.onnx` and `treenet_denoise_xtrans.onnx`, respectively.

### Kandinsky ImageSR 2.0 (`kandinsky_imagesr_2_q8`, `kandinsky_imagesr_2_bf16`, `kandinsky_imagesr_2_int8`) · Labs

- Source: [kandinskylab/kandinsky-image-sr](https://github.com/kandinskylab/kandinsky-image-sr)
  (commit `968896e3842cfba27ec459ece48091fb9d698d5c`), code under the MIT License, "Copyright
  (c) 2026 kandinskylab" and "Copyright (c) 2026 gen-ai-team". The model cards of both weight
  repositories declare `license: mit`; the BF16 card says: "The transformer and pipeline use the
  MIT License. The bundled VAE comes from the Apache-2.0-licensed
  `black-forest-labs/FLUX.1-schnell` release." The GGUF repository ships the MIT text in its
  `LICENSE` file (copyright 2026 gen-ai-team).
- Assets, each pinned by revision, size and SHA-256 (Hugging Face LFS metadata, checked against
  the downloaded bytes):
  - BF16 transformer: `transformer/diffusion_pytorch_model.safetensors` of
    [kandinskylab/Kandinsky-ImageSR-2.0](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0)
    at `7b97cf49816622f60b1b5282dab0e1d24b553171`, saved as
    `kandinsky_imagesr_2_transformer_bf16.safetensors`, `7,929,931,224` bytes, SHA-256
    `ec04f8d456b197bb0281d0ea7bb263f096d4ba3899233fa5c2ff8aceea8796af`. It carries the
    precomputed zero-text conditioning and visual modulation for 26 timesteps.
  - Q8_0 transformer: `Kandinsky-ImageSR-2.0-x1-Q8_0.gguf` of
    [kandinskylab/Kandinsky-ImageSR-2.0-GGUF](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-GGUF)
    at `c81ed13a3095b61319473e1c32ae620e0a68db9d`, `4,243,504,000` bytes, SHA-256
    `4e56a9da4e37f0114283d2a62bdcf240a7047a3e2252d9fd73568b8f4aff5ac7`.
  - INT8 ConvRot transformer (`kandinsky_imagesr_2_int8`, AMD ROCm only):
    `Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors` of
    [kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot/tree/5e70a96166b13154cad9f773d1fc3d66a27f3946)
    at `5e70a96166b13154cad9f773d1fc3d66a27f3946`, `4,002,479,920` bytes, SHA-256
    `0235bdb16fa3c6c1169975b247f70f52127ceecae76b58399955a2172ddaf084` (the same bytes as at
    `6765eaa767918e1745f2c3f3138d00782a05fd65` below). Its card declares `license: mit` and
    `base_model_relation: quantized`; the repository ships the MIT text in `LICENSE`
    ("Copyright (c) 2026 kandinskylab / gen-ai-team"). LocalSR runs it with its own Triton
    kernels and `torch._int_mm` (`src/localsr/image_models/kandinsky_sr/int8_convrot.py`). The
    upstream runtime and ComfyUI's comfy-kitchen (Apache-2.0; its CUDA build links the NVIDIA
    CUDA runtime under NVIDIA's licence) were only used as a measured comparison and are not
    shipped.
  - VAE (all three variants, one file): `vae/diffusion_pytorch_model.safetensors` of the BF16
    repository at the revision above (the GGUF repository has the same bytes), saved as
    `flux1_schnell_vae.safetensors`, `167,666,902` bytes, SHA-256
    `f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3`. It is the AutoencoderKL
    of [black-forest-labs/FLUX.1-schnell](https://huggingface.co/black-forest-labs/FLUX.1-schnell),
    Apache-2.0, copyright Black Forest Labs.
- The Apple Silicon MLX backend generates its rotated 8-bit weights locally from the same
  MIT-licensed Q8_0 asset above. It uses the existing MLX wheels (MIT, copyright 2023 Apple Inc.)
  and a LocalSR implementation of the published ConvRot method. The following MIT reference
  artifacts are by Kandinsky Lab (copyright 2026 kandinskylab and 2026 gen-ai-team). LocalSR
  references their method and converts the installed GGUF on-device.
  - Official INT8 ConvRot at `6765eaa767918e1745f2c3f3138d00782a05fd65`,
    `Kandinsky-ImageSR-2.0-INT8-ConvRot.safetensors`,
    4,002,479,920 bytes, SHA-256 `0235bdb16fa3c6c1169975b247f70f52127ceecae76b58399955a2172ddaf084`.
    [Hugging Face](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-INT8-ConvRot/tree/6765eaa767918e1745f2c3f3138d00782a05fd65)
  - Official W4A8 ConvRot at `c2ddce62c716f7b7b5f552eeea96b6dcb15988b7`,
    `Kandinsky-ImageSR-2.0-W4A8-ConvRot.safetensors`,
    2,282,267,860 bytes, SHA-256 `230402d7e2fb34a3b1babc8bb2f6df7cf4a5e001f72f2a9f063cc4fae6d064fd`.
    [Hugging Face](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-W4A8-ConvRot/tree/c2ddce62c716f7b7b5f552eeea96b6dcb15988b7)
  - Official ConvRot runtime and exporter at `908daa1a26cf942b1ecb06a0b02cab5776e39bb6`.
    [Kandinsky ImageSR runtime](https://github.com/kandinskylab/kandinsky-image-sr/tree/908daa1a26cf942b1ecb06a0b02cab5776e39bb6)
- The configuration files of the release (`model_index.json`, `transformer/config.json`,
  `vae/config.json`) are not downloaded: their values are built into
  `src/localsr/image_models/kandinsky_sr`, which vendors the pipeline under MIT (see its
  `NOTICE.md`). Safetensors and GGUF files only; no pickle is read.
- Labs photo model in Upscale (×1 enhancement at the same size, ×2 and ×4, with Creativity
  0 to 8); never a fix or a preset choice. Its training data is not described in the release and
  was not checked.


### Kandinsky ImageSR 2.0 Flash (`kandinsky_imagesr_2_flash_q8`) · Labs

- Flash transformer (MIT, Kandinsky Lab): [Q8_0 GGUF release](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF/tree/4c1adf1eac12d9a48734c28583c834aa9fb77a6d),
  `Kandinsky-ImageSR-2.0-Flash-Q8_0.gguf`, 2,198,999,776 bytes, SHA-256
  `44cc74a132d8f06a570b2ec6954d8542772bf0b54e9314bf576a871991af80b9`.
  The pinned SHA256SUMS records the digest; the revision's
  [LICENSE](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash-GGUF/blob/4c1adf1eac12d9a48734c28583c834aa9fb77a6d/LICENSE)
  is MIT, copyright 2026 kandinskylab and gen-ai-team. The VAE is the same Apache-2.0
  FLUX.1-schnell VAE listed above.
- Code adapted from kandinsky-image-sr 1.2.0 (MIT, copyright 2026 kandinskylab and gen-ai-team),
  `python/kandinsky_image_sr-1.2.0-py3-none-any.whl` in the
  [Flash release](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0-Flash/tree/18fa6a871d88c80bc02c92cfe36e8d8eaf98bff6),
  29,172 bytes, SHA-256 `f72576fed4d05af863aa91ae14290848c02b753da9ec3f200910512863455cea`.
  File size is from the Hugging Face API and the SHA-256 is computed from the pinned wheel.
  The MLX cache is derived locally from the verified GGUF.
- The optional TAEF1 preview decoder (MIT, Ollin Boer Bohan) works with Q8, BF16 and Flash (not INT8).
  [Pinned release](https://huggingface.co/madebyollin/taef1/tree/b1b2d00e9e440cfbf3dedb34266864da86016ceb),
  `diffusion_pytorch_model.safetensors`, saved as `taef1.safetensors`,
  9,848,636 bytes, SHA-256
  `47a6c2bff850da04b267cab70fe3553fef57255eb9a8e76852baa0a87850e54d`.
  The pinned [model card](https://huggingface.co/madebyollin/taef1/blob/b1b2d00e9e440cfbf3dedb34266864da86016ceb/README.md)
  declares `license: mit`; the repository has no LICENSE file of its own, and the TAESD
  project it comes from carries the MIT text,
  [Copyright (c) 2023 Ollin Boer Bohan](https://github.com/madebyollin/taesd/blob/main/LICENSE).
- Labs photo model in Upscale (×1 at the same size, ×2 and ×4, with Creativity 0 to 8), listed
  only while its switch in Settings › Labs is on (off by default); never a fix or a preset
  choice. Its memory need grows with the result (the release card's BF16 peaks: 8.38 GiB at
  4096², 13.81 GiB at 6144², 21.41 GiB at 8192² on an H100). Its training data is not
  described in the release and was not checked.

### VOSR 2.0 (`vosr_2`) · Labs

The three weight files come from [CSWRY/VOSR on Hugging Face](https://huggingface.co/CSWRY/VOSR/tree/f24b3061b7f350b81e1907bdcfc27f71fb4ff3f3)
at revision `f24b3061b7f350b81e1907bdcfc27f71fb4ff3f3`. Sizes and SHA-256 digests are from that revision's Hugging Face LFS metadata.

| Component and source | Licence and holder | File and size | SHA-256 |
| --- | --- | --- | --- |
| [VOSR 2.0 1.4B](https://github.com/cswry/VOSR/tree/516f292b99cf23c76fdc33351e86dc4f97711fe8) | Apache-2.0, Rongyuan Wu and the VOSR authors | `VOSR2/checkpoints/ema_model.safetensors`, 5,576,385,424 bytes | `bdcaa81e4c675b6074de643e27daafe73eb8125d4d0264d1bf30a004e9644b71` |
| [Qwen-Image 2D VAE](https://github.com/cswry/VOSR/blob/516f292b99cf23c76fdc33351e86dc4f97711fe8/models/qwenimage_vae2d.py) | Apache-2.0, Qwen-Image Team, Wan Team and The HuggingFace Team | `Qwen-Image-vae-2d/diffusion_pytorch_model.safetensors`, 178,418,892 bytes | `1dd2c67f3f29734d48709513ed181d4f351966d76ba95f77a5cff8e1daf547fa` |
| [DINOv2 ViT-L/14](https://github.com/facebookresearch/dinov2) | Apache-2.0, Meta Platforms, Inc. and affiliates | `torch_cache/checkpoints/dinov2_vitl14_pretrain.pth`, 1,217,586,395 bytes | `d5383ea8f4877b2472eb973e0fd72d557c7da5d3611bd527ceeb1d7162cbf428` |

LocalSR adapts the VOSR inference code and its Qwen-Image 2D VAE from the VOSR code revision linked above.
The DINOv2 inference layers also draw on [ComfyUI-VOSR2](https://github.com/ylchen333/ComfyUI-VOSR2/tree/6a21810b3f4f1a0ffc477c55330db0ac03c671f0)
by the ComfyUI-VOSR2 contributors (Apache-2.0). LocalSR builds all three components locally with PyTorch and keeps the first 18 DINOv2 blocks. The Apache-2.0 licence text is in `src/localsr/image_models/vosr/LICENSE`.

### Steppe 2.1 Recursive (`steppe_2_1_recursive_20m`, `steppe_2_1_recursive_100m`, `steppe_2_1_recursive_500m`) · Labs

The three recursive 1-step transformer checkpoints come from [TensorForger/Steppe-AyVAE-2D on Hugging Face](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) at revision `e6ff1f3b1e3082cc58ebe798a9974a465b137fc0`, and the shared AyVAE-2D autoencoder comes from [TensorForger/AyVAE-2D on Hugging Face](https://huggingface.co/TensorForger/AyVAE-2D/tree/7e98b5c01cb1a531032fcfabab90b5a4e44740fd) at revision `7e98b5c01cb1a531032fcfabab90b5a4e44740fd`. Sizes and SHA-256 digests are from those revisions' Hugging Face LFS metadata.

| Component and source | Licence and holder | File and size | SHA-256 |
| --- | --- | --- | --- |
| [Steppe-AyVAE-2D Recursive 20M](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) | MIT, Copyright (c) 2026 TensorForger | `steppe_ayvae_recursive_20M_1step.safetensors`, 40,582,800 bytes | `8794280ca6dfe788d76ada9c1fdaf0386199199b22b7be95d83eeeeb35aad47e` |
| [Steppe-AyVAE-2D Recursive 100M](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) | MIT, Copyright (c) 2026 TensorForger | `steppe_ayvae_recursive_100M_1step.safetensors`, 205,144,008 bytes | `4e29c6b974b3ad121a3ff4a9dfaeeeff27cfae0cbd25218654f080b620374e03` |
| [Steppe-AyVAE-2D Recursive 500M](https://huggingface.co/TensorForger/Steppe-AyVAE-2D/tree/e6ff1f3b1e3082cc58ebe798a9974a465b137fc0) | MIT, Copyright (c) 2026 TensorForger | `steppe_ayvae_recursive_500M_1step.safetensors`, 1,005,438,248 bytes | `ff903012c9ff37b2bd5df817e070aa377e56099628e26e0887a22ff8806bf84c` |
| [AyVAE-2D](https://huggingface.co/TensorForger/AyVAE-2D/tree/7e98b5c01cb1a531032fcfabab90b5a4e44740fd) | MIT, Copyright (c) 2026 TensorForger; adapted from [KVAE-2D-3.0](https://github.com/kandinskylab/kvae) (MIT, Copyright (c) 2025 Kandinsky Lab) | `ayvae_2d.safetensors`, 363,890,612 bytes | `a11885cc512098dccb8320ca52ae1e77c26775cf0dfed03bc5d0c9a6de08c927` |

LocalSR vendors an offline adaptation of the Steppe AyVAE-2D inference modules in `src/localsr/image_models/steppe/` with the MIT `LICENSE` and `NOTICE` (retaining both TensorForger's and Kandinsky Lab's KVAE-2D-3.0 MIT notices). All four files are optional downloads checked by size and SHA-256 and are never bundled in installers.

### Kandinsky VSR 2.0 (`kandinsky_vsr_2_q8`) · Labs

- Source: [kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF](https://huggingface.co/kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-GGUF)
  at commit `5932d05392420b67c1dac144d74212c442f0079e`, `license: mit` in its model card, whose
  License section says: "The GGUF transformer, the KVAE and the latent upscalers are released
  under the MIT license, like the base model." The base model is
  [kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-Diffusers](https://huggingface.co/kandinskylab/Kandinsky-6.0-VSR-2.0-distilled2steps-Diffusers)
  (`license: mit`, commit `8e0e442f31ddb946d5249da15f4d4ab1eff3bbb4`). Holder: Kandinsky Lab; the
  reference code, [kandinskylab/kandinsky-6-sr](https://github.com/kandinskylab/kandinsky-6-sr)
  (commit `45594943c2929538392ca3bf6272621b6dc7740c`), is MIT, "Copyright (c) 2026 kandinskylab".
  The GGUF repository has no separate `LICENSE` file.
- Assets, each pinned by the revision above, size and SHA-256 (Hugging Face LFS metadata):
  - Q8_0 transformer: `Kandinsky-6.0-VSR-2.0-distilled2steps-Q8_0.gguf`, `1,517,321,824` bytes,
    SHA-256 `c89c35dfcf858cd72c494adad7561a456b1641681b628f7c85ebf1e9f180ea75`.
  - KVAE (BF16): `vae/diffusion_pytorch_model.safetensors`, saved as
    `kandinsky_vsr_2_kvae_bf16.safetensors`, `3,477,800,286` bytes, SHA-256
    `76460024619d6be1618bea3d676b0164f597106f0a518cae306f71b66433266e`.
  - Latent upscalers (x2 and x4 in one bank, BF16): `latent_upscaler/diffusion_pytorch_model.safetensors`,
    saved as `kandinsky_vsr_2_latent_upscalers.safetensors`, `7,308,101,968` bytes, SHA-256
    `ee43faf02cda418cf368a9c391e27f90045b440d16088ad0c3d1a04b763dcd91`. The engine reads only
    the half the job's scale uses.
- The configuration files of the release (`model_index.json`, `transformer/config.json`,
  `vae/config.json`, `latent_upscaler/config.json`, `scheduler/scheduler_config.json`) are not
  downloaded: their values are built into `src/localsr/video_models/kandinsky_vsr`, which runs
  Diffusers' Kandinsky 6 SR classes (Apache-2.0); see its `NOTICE.md`. Safetensors and GGUF files
  only; no pickle is read.
- Labs video model in video Upscale. ×2.25 uses a 1.125× bilinear pre-resize and the ×2 bank.
  NVIDIA CUDA and AMD ROCm also offer native ×4. Output is resized to the selected Size.
  Its training data is not described in the release and was not checked.

### DDColor (`ddcolor_modelscope`)

- Exact upstream asset: `pytorch_model.bin` from
  [`piddnad/ddcolor_modelscope`](https://huggingface.co/piddnad/ddcolor_modelscope) pinned at
  commit `060f67494e31883a4b13cb27f889f3154847ada4` (saved locally as `ddcolor_modelscope.pth`).
- Size: `911,914,869` bytes (DDColor-L).
- SHA-256: `d81711971ec59200da26d5e8a1afae8dd3778d495ea8ad7a7dadc769f403f7e7`.
- Code/checkpoint terms: [Apache-2.0](https://github.com/piddnad/DDColor/blob/master/LICENSE) in
  the upstream [piddnad/DDColor](https://github.com/piddnad/DDColor) repository and the
  Hugging Face model repository. The vendored inference code and Apache-2.0 notice are in
  `src/localsr/image_models/ddcolor/NOTICE.md`.
- Training data: ImageNet. As with the other checkpoints trained on ImageNet in this catalogue,
  LocalSR follows the Apache-2.0 license the author grants for the weights and records the
  training data here.
- Load: tensors only (`torch.load(weights_only=True)`) after size and SHA-256 verification.

The two HAT face checkpoints were removed in 0.7.0 and are ignored by the application.
No restoration weights are bundled with the application. The installers do carry three small
fixed text-conditioning tensors that the video models need instead of a text encoder:
`src/localsr/video_models/flashvsr/posi_prompt.safetensors` (from FlashVSR, Apache-2.0) and
`src/localsr/video_models/seedvr2/pos_emb.safetensors` / `neg_emb.safetensors` (from ByteDance's
SeedVR2 release, Apache-2.0). Each is a byte-for-byte tensor conversion of the upstream file; the
`NOTICE.md` beside it records the source and SHA-256.

### Architecture code for your own checkpoints

Spandrel 0.4.2 (MIT) loads most own checkpoints. Two newer architectures by Philip Hofmann
(`Phips` / `Phhofm`) that are not yet in a released Spandrel package are vendored directly:

- **NERVE** (#154): the network from
  [chaiNNer-org/spandrel#333](https://github.com/chaiNNer-org/spandrel/pull/333) at commit
  `3429b70e043a96838b5f10d2fe275e56f69e5c69` (upstream
  [Phhofm/traiNNer-redux](https://github.com/Phhofm/traiNNer-redux) `nerve_arch.py` at
  `9ecb9adf80160d4bf85f0e7c6d95ffdb8bba315b` and
  [Phips/NERVE](https://huggingface.co/Phips/NERVE), Apache-2.0), with its MIT Spandrel loader
  from PR #333. Notices and modifications: `src/localsr/image_models/nerve/NOTICE.md`.
- **HEART** (#154): the network from
  [chaiNNer-org/spandrel#334](https://github.com/chaiNNer-org/spandrel/pull/334) at commit
  `2778b9f8231fd3fcc766aff83d37c50c6f45e146` (upstream
  [Phhofm/traiNNer-redux](https://github.com/Phhofm/traiNNer-redux) `heart_arch.py` at
  `cb3f6f256b9131109d00893bad53abb4d08e033b` and
  [Phips/HEART](https://huggingface.co/Phips/HEART), Apache-2.0; building blocks from
  [XPixelGroup/HAT](https://github.com/XPixelGroup/HAT) Apache-2.0,
  [2minkyulee/i-LN](https://github.com/2minkyulee/i-LN) Apache-2.0,
  [Rift73/DRFT](https://github.com/Rift73/DRFT) MIT, and
  [dslisleedh/SST](https://github.com/dslisleedh/SST) MIT), with its MIT Spandrel loader from
  PR #334. Notices and modifications: `src/localsr/image_models/heart/NOTICE.md`.
- **PULSE**: independent MIT reimplementation of Philip Hofmann's
  [PULSE](https://huggingface.co/Phips/PULSE) specification from
  [HerRei/localsr-models](https://github.com/HerRei/localsr-models) release `v1` (`pulse_arch.py`),
  with a LocalSR Spandrel loader. Notices and modifications: `src/localsr/image_models/pulse/NOTICE.md`.
- **WinkyNet**: adapted from the Apache-2.0 reference `winkynet.py` of
  **WinkyUpscaler 2 by Luca Castelli / getwinky.me** ([zyromay/Winky](https://github.com/zyromay/Winky)),
  with a LocalSR Spandrel loader in `src/localsr/image_models/winkynet.py`.

The architecture code licence says nothing about a checkpoint's terms: each checkpoint's
author sets those.

## Video restoration (Labs)

### LocalSR Live ×2 (`localsr_live_x2_v1`) · Labs

Doubles videos up to 1280×720 in real time on the Neural Engine of Apple silicon Macs (the Live
×2 video mode, `core/live_video.py`), offered only while its switch in Settings › Labs is on.

- File: `2xLocalSRLive_PULSE-32x4.safetensors` (PULSE, width 32, 4 blocks, ×2, 78,060
  parameters), `313,192` bytes, SHA-256
  `bfc55174cc2719d86e15407c6f2e0eef1d4fe3fc6fc172e96972c86083ad9227`, published in
  [`HerRei/localsr-app-models` `v2`](https://github.com/HerRei/localsr-app-models/releases/tag/v2).
- Weights and licence: [PolyForm Shield License 1.0.0](https://github.com/HerRei/localsr-app-models/blob/main/LICENSE)
  with the media output clarifications and required notice in
  [`NOTICE.md`](https://github.com/HerRei/localsr-app-models/blob/main/NOTICE.md) (commercial rights
  in user photos and videos processed through LocalSR are unrestricted; competing apps, plugins,
  hosted APIs, and model distillation are not permitted). The PULSE architecture code is LocalSR's
  own (`src/localsr/image_models/pulse`).
- Training: an L1 distillation of LocalSR Photo M (`localsr_best_x4_v1`, own model, CC BY 4.0) run
  on whole frames and resized to ×2, the app's own ×4 + resample route; no GAN or perceptual loss.
  14,176 crop pairs from 1,772 frames:
  - REDS (`train_sharp`, 1,180 frames; half of all training frames went through an x264 CRF 20–34
    round trip): Seungjun Nah, Sungyong Baik, Seokil Hong, Gyeongsik Moon, Sanghyun Son, Radu
    Timofte and Kyoung Mu Lee, "NTIRE 2019 Challenge on Video Deblurring and Super-Resolution:
    Dataset and Study", CVPR Workshops 2019. Licensed under
    [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); the REDS4 clips (000, 011, 015,
    020) were left out.
  - NTIA/ITS HDTV test sequences (6 clips × 30 frames): works of the US government, public domain.
  - NASA 4K video (9 clips, 20–50 frames each): works of NASA, public domain in the US; NASA's
    media guidelines ask not to imply endorsement, which LocalSR does not.
- Evaluation: `Notes/080-work/moonshots-1222/realtime-ane-video/REPORT.md` (held-out NASA clips
  against true 1440p frames: rs25 39.83 dB / LPIPS 0.054 against 39.12 / 0.072 for Photo S ×4 +
  Lanczos; Core ML against PyTorch 63–67 dB; 24 of 24 ops on the Neural Engine of an M1 Pro).

### FlashVSR v1.1 Tiny

- The bundled Triton block-sparse attention kernel is adapted from OpenImagingLab's
  Apache-2.0 `operators/flashvsr_attn` source at revision
  `b515ffc6dba57fdc9ad84c66cadd87d05f27590a`. The adaptation uses the existing FlashVSR
  v1.1 weights. [Upstream source](https://github.com/OpenImagingLab/FlashVSR_Plus/tree/b515ffc6dba57fdc9ad84c66cadd87d05f27590a/operators/flashvsr_attn)
- Weights (`flashvsr_v11`, not bundled): downloaded from
  [JunhaoZhuang/FlashVSR-v1.1](https://huggingface.co/JunhaoZhuang/FlashVSR-v1.1/tree/2aa7e1f3ab50e743537d1eca243fb0bff442b336)
  at revision `2aa7e1f3ab50e743537d1eca243fb0bff442b336` (model card: `license: apache-2.0`,
  ungated), checked by size and SHA-256:
  - `diffusion_pytorch_model_streaming_dmd.safetensors`: `5,676,070,392` bytes, SHA-256
    `bd28180edcf3446c028e32fc6b731a80bf7e4da2ab4caac3186b9499964d37be`.
  - `LQ_proj_in.ckpt`: `575,694,948` bytes, SHA-256
    `d6d011cdaaba6a52645086caa08fa04124e746f6ca568140a24007591142bfd2`.
  - `TCDecoder.ckpt`: `189,018,333` bytes, SHA-256
    `e224bdcf2f52745cbf4d393ff5374c2ba09e90285d5d19062d2bf63b915b6161`.

### FlashVSR+ Turbo and Base (`flashvsr_plus_turbo`, `flashvsr_plus_base`)

- Model and code: FlashVSR+ by Ruchang Yao et al.
  ([OpenImagingLab/FlashVSR_Plus](https://github.com/OpenImagingLab/FlashVSR_Plus), commit
  `b515ffc6dba57fdc9ad84c66cadd87d05f27590a`), Apache-2.0. The stream schedule, joint top-k
  block selection, and Turbo sliding-window layers are ported into `torch_flashvsr/` (see
  `src/localsr/video_models/flashvsr/NOTICE.md`).
- Weights (not bundled): downloaded from
  [ruchangyao/FlashVSR_plus](https://huggingface.co/ruchangyao/FlashVSR_plus/tree/46b79520946ac67dec94d1566490690953c7debc)
  at revision `46b79520946ac67dec94d1566490690953c7debc` (model card: `license: apache-2.0`,
  ungated). Sizes and SHA-256 digests are verified against that revision's Hugging Face LFS
  metadata. The unused `Wan2.1_VAE.pth` is not downloaded.
  - `turbo/dit.safetensors` (`dit.safetensors`): `5,676,070,392` bytes, SHA-256
    `7862b92178176fa3aebc34c6c071daca6b56ab1dddb8e7ff9a01c47f5226ec8b`.
  - `turbo/lq_proj_in.safetensors` (`lq_proj_in.safetensors`): `1,151,384,272` bytes, SHA-256
    `e77b378ae12342eefbb58f924256f362a151b93ce73dd32808fcdaca9c051496`.
  - `base/dit.safetensors` (`dit.safetensors`): `5,676,070,392` bytes, SHA-256
    `58d64c1f1b3a559bafb69bb014f3ab2745e800c89435afdc154966eb96bc7459`.
  - `base/lq_proj_in.safetensors` (`lq_proj_in.safetensors`): `1,151,384,272` bytes, SHA-256
    `a1fe997f19060171db8dd4d58c30debc78ddfcc357b63481798792a38a356d8d`.
  - `TCDecoder.ckpt` (both bundles, byte-identical to FlashVSR v1.1): `189,018,333` bytes,
    SHA-256 `e224bdcf2f52745cbf4d393ff5374c2ba09e90285d5d19062d2bf63b915b6161`.
- Training data: the model card cites `Wan-AI/Wan2.1-T2V-1.3B` as the base model and
  `ruchangyao/FlashVSR_Plus_Dataset`; LocalSR has not audited that dataset separately and follows
  the authors' Apache-2.0 grant for the weights.
- Policy: optional checksum-pinned Labs downloads for NVIDIA CUDA and AMD ROCm (12 GB VRAM);
  not supported on Apple Silicon (no MLX port).

### SeedVR2-3B FP16, FP8 and Q4 (`seedvr2_3b`, `seedvr2_3b_fp8`, `seedvr2_3b_q4`, and Recover `seedvr2_recover_3b_q4`)

- Model: SeedVR2 by ByteDance Seed ([ByteDance-Seed/SeedVR2-3B](https://huggingface.co/ByteDance-Seed/SeedVR2-3B)),
  Apache-2.0. The FP16 and FP8 checkpoints and the VAE are
  [numz/SeedVR2_comfyUI](https://huggingface.co/numz/SeedVR2_comfyUI) at commit
  `09ced71023636e9bc8cdf9cdecfb2625d1e691e8`.
- Q4 (`seedvr2_ema_3b-Q4_K_M.gguf`): a GGUF quantisation by cmeka
  ([cmeka/SeedVR2-GGUF](https://huggingface.co/cmeka/SeedVR2-GGUF), Apache-2.0), downloaded from
  [AInVFX/SeedVR2_comfyUI](https://huggingface.co/AInVFX/SeedVR2_comfyUI) at commit
  `d815ba1097e3bb6afb121f961545782ae0bbdaa8`, whose card states "The code and model weights are
  released under the Apache 2.0 License". Size: `1,995,344,224` bytes; SHA-256:
  `e665e3909de1a8c88a69c609bca9d43ff5a134647face2ce4497640cc3597f0e`.
- Recover (`seedvr2_recover_3b_q4`, Labs) runs the same Q4 file and VAE for one-step photo
  restoration; it adds no weights and no other terms.
- The three sizes share one VAE (`ema_vae_fp16.safetensors`) in one folder, so it is downloaded once.
  Every file is checked by size and SHA-256 before it is used; the weights are not part of the installers.

### SeedVR2-7B Q4 and 7B Sharp Q4 (`seedvr2_7b_q4`, `seedvr2_7b_sharp_q4`)

- Model: SeedVR2 7B by ByteDance Seed ([ByteDance-Seed/SeedVR2-7B](https://huggingface.co/ByteDance-Seed/SeedVR2-7B),
  Apache-2.0, which publishes both the 7B and the 7B Sharp checkpoint). The Q4_K_M GGUF quantisations
  are by cmeka ([cmeka/SeedVR2-GGUF](https://huggingface.co/cmeka/SeedVR2-GGUF), Apache-2.0),
  downloaded from [AInVFX/SeedVR2_comfyUI](https://huggingface.co/AInVFX/SeedVR2_comfyUI) at commit
  `d815ba1097e3bb6afb121f961545782ae0bbdaa8`, the same repository and commit as the 3B Q4 and
  with the same Apache-2.0 statement on its card.
- 7B Q4 (`seedvr2_ema_7b-Q4_K_M.gguf`): `4,758,306,592` bytes; SHA-256:
  `db9cb2ad90ebd40d2e8c29da2b3fc6fd03ba87cd58cbadceccca13ad27162789`.
- 7B Sharp Q4 (`seedvr2_ema_7b_sharp-Q4_K_M.gguf`): `4,758,306,592` bytes; SHA-256:
  `7aed800ac4eb8e0d18569a954c0ff35f5a1caa3ed5d920e66cc31405f75b6e69`.
- Size and SHA-256 are the Hugging Face LFS metadata of that commit. Both models use the 3B's
  VAE (`ema_vae_fp16.safetensors`, [numz/SeedVR2_comfyUI](https://huggingface.co/numz/SeedVR2_comfyUI)
  at `09ced71023636e9bc8cdf9cdecfb2625d1e691e8`); the two 7B models are a family of their own,
  so their folder holds a second copy of it. Every file is checked by size and SHA-256 before it is
  used; the weights are not part of the installers.

## Temporal denoise (no model)

Temporal denoise (`temporal_denoise`, 0.7.0) runs no model: it is LocalSR's own motion-compensated
average over neighbouring frames, written from the published method (Dubois and Sabri, 1984, with
the match weighting of non-local means, Buades et al., 2005) on OpenCV's DIS optical flow
(Apache-2.0; Kroeger et al., ECCV 2016). It adds no download and no licence.

Considered and **not shipped**, with the reason:

- **FastDVDnet** (Tassano, Delon, Veit, CVPR 2020; code and the weights in the repository are MIT).
  The weights were trained on the 2017 DAVIS training videos, which are licensed CC BY-NC 4.0
  (`davischallenge.org`, non-commercial), so the weights do not have clear commercial rights.
  Measured only as a reference in the bake-off (`Notes/070-work/vtemp`). Retraining the same
  network on clear-rights clips would remove the objection.
- **DVDnet** (same author): GPL-3.0 code.
- **VRT and RVRT** (Liang et al.): GitHub detects no standard licence in either repository, and
  their video-denoising weights were trained on DAVIS as well, per the papers.
- **FFmpeg `hqdn3d`, `vaguedenoiser`, `owdenoise`, `pp7`, `spp`, `fspp`, `uspp`**: GPL-gated in
  FFmpeg's `configure` (`*_filter_deps="gpl"`), so they cannot be in the LGPL media runtime.
  `nlmeans`, `atadenoise`, `bm3d`, `fftdnoiz` and `dctdnoiz` are LGPL, but none is in the runtime's
  filter allowlist (`packaging/ffmpeg/codec-policy.json`: buffer, scale, format, bwdif); adding one means
  rebuilding the runtime on every platform, and the own filter measured better than `fftdnoiz`,
  the best of them, at 10 and 20 noise levels.

## Frame interpolation

### RIFE 4.26 (`rife_4_26`)

- Model: Practical-RIFE v4.26 by hzwer ([hzwer/Practical-RIFE](https://github.com/hzwer/Practical-RIFE)),
  described in Huang et al., ECCV 2022. The author recommends 4.25 for most scenes;
  LocalSR selected 4.26 based on the synthetic comparison in [video support](video-support.md).
- Terms: the project is [MIT](https://github.com/hzwer/Practical-RIFE/blob/main/LICENSE), and its
  README states that linked trained models are under the same MIT license. The vendored code and
  MIT text are in `src/localsr/video_models/rife/NOTICE.md`.
- Official copy: `train_log/flownet.pkl` in the v4.26 archive linked by the README on Google Drive
  (file `1gViYvvQrtETBgU1w8axZSsr7YUuw31uy`).
- Download: `flownet_v4.26.pkl` from [HolyWu/vs-rife's model release](https://github.com/HolyWu/vs-rife/releases/tag/model).
  On 2026-11-09 its bytes matched both the official Drive archive and hzwer's
  [Hugging Face zip](https://huggingface.co/hzwer/RIFE); installation checks size and SHA-256.
- Size: `24,636,301` bytes; SHA-256: `45c7f74156704769dc9f85cfcaf8552e1e926f9399dcfa3a553dee88fac6f53f`.
- Load: tensors only (`torch.load(weights_only=True)`); training-only `teacher` tensors are
  ignored, and every network tensor must match.
- Training data: not stated by the README; the RIFE paper trains on Vimeo-90K, whose terms are
  not published on its [project page](http://toflow.csail.mit.edu/). LocalSR follows the
  license the author grants for the weights.
- Alternatives checked: v4.25 (`6615790efd627772917205db291f51cd392528a157ecbb2ecaeec3bff8eb6de2`)
  and v4.25 lite (`81cdba223fe72a120130cc8552e5d2ecac824259d406f0c15323b3decf96b8b1`),
  each matched to the official Drive archive. The unofficial "heavy" files were excluded.
  GMFSS was excluded because its forward-warping kernel is academic-use only.

## Audio cleanup

### DeepFilterNet3 (`deepfilternet3`)

- Model: DeepFilterNet3 by Hendrik Schröter ([Rikorose/DeepFilterNet](https://github.com/Rikorose/DeepFilterNet)),
  described in Schröter et al., INTERSPEECH 2023.
- Exact upstream asset: `models/DeepFilterNet3_onnx.tar.gz` pinned at commit
  `7b14b895fe7fc42cab72b4a4c1e49c982bd6404b`.
- Size: `7,983,136` bytes.
- SHA-256: `c94d91f70911001c946e0fabb4aa9adc37045f45a03b56008cb0c8244cb63616`.
- Terms: all code and pretrained model weights in the official repository are dual-licensed under
  either [MIT](https://github.com/Rikorose/DeepFilterNet/blob/main/LICENSE-MIT) or
  [Apache-2.0](https://github.com/Rikorose/DeepFilterNet/blob/main/LICENSE-APACHE), at the
  user's option (`MIT OR Apache-2.0`).
- Contents & runtime: `enc.onnx`, `erb_dec.onnx`, `df_dec.onnx`, and `config.ini`, executed on
  CPU via ONNX Runtime (`onnxruntime`).
- Policy: optional download on first use through the same HTTPS, size, SHA-256, and
  atomic-install checks as other catalog models; never bundled.

### DPDFNet (`dpdfnet8_48khz_hr`)

- Model: DPDFNet (`dpdfnet8_48khz_hr`) by Ceva ([ceva-ip/DPDFNet](https://github.com/ceva-ip/DPDFNet),
  [Hugging Face](https://huggingface.co/Ceva-IP/DPDFNet)).
- Exact upstream asset: `onnx/dpdfnet8_48khz_hr.onnx` pinned at Hugging Face commit
  `dd6818d00f50c836fed43a6243ebe49116de5964`.
- Size: `14,857,107` bytes.
- SHA-256: `7b3afbb260a08fe9af3d16e3bda992971be1e7e951d1dee7c2d235f5c43f5631`.
- Terms: [Apache-2.0](https://github.com/ceva-ip/DPDFNet/blob/main/LICENSE).
- Contents & runtime: `dpdfnet8_48khz_hr.onnx` streaming ONNX model, executed on CPU via ONNX
  Runtime (`onnxruntime`).
- Policy: optional download on first use through the same HTTPS, size, SHA-256, and
  atomic-install checks as other catalog models; never bundled.

## Image-editing models

The Edit task's bundles are listed in `src/localsr/core/edit_catalog.json` with the exact
upstream revision, byte size and SHA-256 of every component; [Image editing](image-editing.md)
describes the bundles and what they need.

- **Qwen Image Edit 2511** — [Qwen](https://huggingface.co/Qwen/Qwen-Image-Edit-2511),
  Apache-2.0, with GGUF diffusion quantizations by Unsloth, the matching Qwen2.5-VL text and
  vision encoders and the Qwen Image VAE.
- **Qwen Image Edit 2511 Small** (`qwen_edit_2511_small`) — LocalSR's own quantisation of
  [Qwen-Image-Edit-2511](https://huggingface.co/Qwen/Qwen-Image-Edit-2511) by Qwen,
  [Apache-2.0](https://www.apache.org/licenses/LICENSE-2.0) (the model card's `license: apache-2.0`;
  the repository has no separate `LICENSE` file).
  Made by LocalSR from Unsloth's Q8_0 GGUF
  ([unsloth/Qwen-Image-Edit-2511-GGUF](https://huggingface.co/unsloth/Qwen-Image-Edit-2511-GGUF),
  revision `52838251db242ddd8e8d0118de36c71006d7c397`) with `sd-cli -M convert` into a Q2_K mix
  and an importance matrix; file `qwen16-M-imat.gguf`, 6,861,712,576 bytes, SHA-256
  `137c641553f851362b23871680a339540df287fe44f86321c275056058273fba`. It uses the same text
  encoder, vision projector and VAE as the Q2_K size. Hosted in the `qwen-image-edit-2511/` folder
  of [HerRei/localsr-models](https://huggingface.co/HerRei/localsr-models/tree/ca81970eeeff526414a127e1c9be4668ee9c9237/qwen-image-edit-2511)
  at revision `ca81970eeeff526414a127e1c9be4668ee9c9237` (`QWEN_SMALL_REVISION` in
  `scripts/refresh_edit_catalog.py`), with the Apache-2.0 `LICENSE` text and a `NOTICE.md` that
  names Qwen's work and Unsloth's file and states that the file was quantised by LocalSR. Attribution is required, commercial use is allowed. *Credit line: Qwen Image Edit
  2511 by Qwen (Apache-2.0), quantised by LocalSR.*
- **Qwen Image Edit 2511 Lightning 4-step** — a LoRA by
  [LightX2V](https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning), Apache-2.0 (the
  model card's `license: apache-2.0`; the companion repository
  [ModelTC/Qwen-Image-Lightning](https://github.com/ModelTC/Qwen-Image-Lightning) carries the
  Apache-2.0 text). A speed add-on of the Qwen Image Edit 2511 bundles, pinned at revision
  `107d238d68b8387e32843d0b4a2e24ceb0d3ad86`.
- **FLUX.2 klein 4B** — [Black Forest Labs](https://huggingface.co/black-forest-labs/FLUX.2-klein-4B),
  Apache-2.0, with GGUF diffusion quantizations by leejet, the Qwen3-4B text encoder (Qwen,
  Apache-2.0, GGUF by Unsloth) and the FLUX.2 autoencoder as published by Comfy-Org (Apache-2.0).
- **FLUX.2 klein 4B · Expand** (`flux2_klein_4b_expand`, Labs) — the outpaint LoRA published by
  [fal](https://huggingface.co/fal/flux-2-klein-4B-outpaint-lora) (the card credits
  [ilkerzgi](https://huggingface.co/ilkerzgi), trained with fal.ai), Apache-2.0 (the model card's
  `license: apache-2.0`; the repository has no separate LICENSE file), a task add-on of FLUX.2
  klein 4B that fills the new area when a photo is expanded. Pinned at revision
  `b11770ac6a3cf9325dcf81742c12b1c4e257880f`:
  `LyNiaZ53Tudg0J6sT8Xbx_pytorch_lora_weights_comfy_converted.safetensors`, `76,038,936` bytes,
  SHA-256 `b8a5142b40f2e24aa1f5cfd0710323188836f49ea70b15b5f85b1e364316bc5b`. Downloaded on demand,
  not included in installers. Attribution is required, commercial use is allowed. *Credit line:
  FLUX.2 klein 4B outpaint LoRA by fal (Apache-2.0).*
- **Mage-Flow-Edit-Turbo** (`mage_flow_edit_turbo_q6_k`, Labs) - [Microsoft Mage](https://github.com/microsoft/Mage)
  ([LICENSE](https://github.com/microsoft/Mage/blob/main/LICENSE), MIT). The
  original `microsoft/Mage-Flow` and `microsoft/Mage-Flow-Edit-Turbo` Hugging Face repositories are
  no longer publicly accessible (an [archived copy of the `microsoft/Mage-Flow-Edit-Turbo` model card](https://web.archive.org/web/20260728070321/https://huggingface.co/microsoft/Mage-Flow-Edit-Turbo)
  records `License: mit`), so LocalSR pins the public MIT repack by Comfy-Org
  ([Comfy-Org/Mage-Flow](https://huggingface.co/Comfy-Org/Mage-Flow), VAE) and the community
  Q6_K diffusion GGUF by johnsor
  ([johnsor/Mage-Flow-Edit-Turbo-GGUF](https://huggingface.co/johnsor/Mage-Flow-Edit-Turbo-GGUF),
  MIT), paired with Qwen3-VL-4B-Instruct text and vision encoders
  ([Qwen/Qwen3-VL-4B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF),
  Apache-2.0). The MIT licence sets no use limits, but Microsoft's
  [README](https://github.com/microsoft/Mage/blob/main/README.md) says: "These models are released
  for research purposes only and are not intended for product or service deployment", and asks
  downstream users to add safeguards such as content moderation before broader use. Microsoft's
  own pipeline screens every edit with a content filter; LocalSR runs the model through
  stable-diffusion.cpp without that filter. So, by the owner's decision of 24 December 2026, the
  bundle is a Labs model (`support_tier: "labs"`): LocalSR never auto-selects it as a default,
  also not on a PC without a dedicated GPU, and it runs only when chosen in the Model Library. Its
  description there states the three facts: Microsoft calls the Mage models "released for research
  purposes only and are not intended for product or service deployment", LocalSR runs this model
  without Microsoft's own content filter, and LocalSR is not endorsed by Microsoft. Attribution is
  required (`attribution_required: true`); because Microsoft states that the Mage models are
  released for research purposes only and not intended for product or service deployment, LocalSR
  marks `commercial_use_allowed: false` ("Not allowed" in the Model Library) while keeping the MIT
  licence link and notice (`MIT License`, `Copyright (c) 2026 Microsoft`) with the model. *Credit
  line: Mage-Flow-Edit-Turbo by Microsoft (MIT).*
- **FLUX.3 Image Klein** (`flux3_image_klein_q4_k_m`, `flux3_image_klein_q8_0`) —
  [Black Forest Labs](https://huggingface.co/black-forest-labs/flux-3-image-klein),
  [FLUX Kommunity License v1.0](https://huggingface.co/unsloth/flux-3-image-klein-GGUF/blob/12ef13ce920d53f45fe805093910c899668b9e76/LICENSE.md).
  Pinned to Unsloth's ungated GGUF quantizations
  ([unsloth/flux-3-image-klein-GGUF](https://huggingface.co/unsloth/flux-3-image-klein-GGUF),
  commit `12ef13ce920d53f45fe805093910c899668b9e76`: `flux-3-image-klein-Q4_K_M.gguf`,
  `3,666,908,064` bytes, SHA-256 `a0fe17e27da7660832a3ae3fe35b9c5cd0d81566a4ea5ec7bb4a26421d4f8542`;
  `flux-3-image-klein-Q8_0.gguf`, `6,092,755,872` bytes, SHA-256
  `af562de40a975439a0f55340221bf48c951e2fc5ad0e11df0bdd73c8091eefcf`, distributed with the
  upstream `LICENSE.md` and `NOTICE.md`), paired with Qwen3-VL-4B-Instruct text encoders
  ([Qwen/Qwen3-VL-4B-Instruct-GGUF](https://huggingface.co/Qwen/Qwen3-VL-4B-Instruct-GGUF),
  Apache-2.0, commit `1cd86afb9a95c410a6038ab3b40d8b578c892266`, Q4_K_M example component
  `Qwen3VL-4B-Instruct-Q4_K_M.gguf`, `2,497,281,664` bytes, SHA-256
  `66358cb18bb6b3b1b6675aa412c7a88ef01d228f481184d13668e5201c730a0a`) and the FLUX.2 autoencoder
  ([Comfy-Org/vae-text-encorder-for-flux-klein-4b](https://huggingface.co/Comfy-Org/vae-text-encorder-for-flux-klein-4b),
  Black Forest Labs, Apache-2.0, commit `5f526678002e43af5551dadb73ce2e8c91b43afe`,
  `split_files/vae/flux2-vae.safetensors`, `336,211,292` bytes, SHA-256
  `868fe7b343cc8f3a19dbcfcafbc3d5f888802be3f89bd81b65b3621a066ce8f3`). Because FLUX Kommunity License
  v1.0 restricts weight redistribution to non-commercial purposes and caps commercial output use
  at Qualifying Users under US$5,000,000 annual gross revenue (including affiliates) alongside the
  Section 4 restrictions (no military, surveillance or biometric use, and no use of the model or
  its outputs to improve a competing model), LocalSR never mirrors these weights on `HerRei/localsr-models`, never
  auto-selects them as a default (`recommendAnyEditModel` keeps `FLUX.2 klein 4B` and `Qwen Image
  Edit 2511` under Apache-2.0 as defaults), and gates both download and inference behind explicit
  `terms_acceptance_required: true` confirmation (`commercial_use_allowed: false`). Required
  Section 3(b) notice, with the Section 3(c) modification statement from Unsloth's `NOTICE.md`
  (both shown in the Model Library next to the download):
  > This FLUX Model is licensed by Black Forest Labs Inc. under the FLUX Kommunity License. Copyright Black Forest Labs Inc. IN NO EVENT SHALL BLACK FOREST LABS INC. BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH USE OF THIS MODEL.
  >
  > Unsloth AI modified this FLUX Model: the transformer weights were quantized to GGUF.

  The person who downloads the model takes the licence from Black Forest Labs directly. Its
  Section 2.e asks commercial users to filter or review outputs for unlawful or infringing content
  and to label outputs as AI-generated where the law requires it; the download checkbox names
  these duties. The licence link in the catalog points to the `LICENSE.md` at the pinned Unsloth
  commit, so it shows the exact text that comes with the downloaded files.
- **Qwen Image 2.1** is not offered in the built-in download catalog (supported only via **Your own
  file**): its Qwen Research License permits research and evaluation only.
- **Kandinsky 5.0 I2I Lite** (`kandinsky_5_i2i_lite_int8`, Labs) — a 6B DiT prompt editor run in a
  disposable two-phase PyTorch/Diffusers child process under `edit_guard`, quantised in-process to
  INT8 blocks (28 steps default, 20 steps Fast, CFG 3.5, deterministic math SDPA by default). Every
  component is under a permissive MIT or Apache-2.0 licence:
  - **DiT (`diffusion`)**:
    [kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers](https://huggingface.co/kandinskylab/Kandinsky-5.0-I2I-Lite-sft-Diffusers)
    by Kandinsky Lab, **MIT**, revision `e473205cc4b002a7daa5e43720966b0b0297ca05`:
    `transformer/diffusion_pytorch_model.safetensors` (`kandinsky_5_i2i_lite_transformer_bf16.safetensors`),
    `12,044,676,976` bytes, SHA-256
    `1a8ee7120084addd0667a25895e39b4413c36742121c5332d44533729d33ae69`.
  - **Text encoder (`text_encoder_1`..`4`, `qwen_vocab`, `qwen_merges`)**:
    [Qwen/Qwen2.5-VL-7B-Instruct](https://huggingface.co/Qwen/Qwen2.5-VL-7B-Instruct) by Qwen,
    **Apache-2.0** ([LICENSE-2.0](https://www.apache.org/licenses/LICENSE-2.0)), revision
    `cc594898137f460bfe9f0759e9844b3ce807cfb5` (byte-identical to the Kandinsky repo's
    `text_encoder/` shards; shard 5 holds only the unused `lm_head.weight` and is not downloaded):
    - `model-00001-of-00005.safetensors`, `3,900,233,256` bytes, SHA-256 `e97b877e47fde53a6c6e77aafb36e58e91ee9d95c4a3eeac6f1b5c0e6a1c986e`
    - `model-00002-of-00005.safetensors`, `3,864,726,320` bytes, SHA-256 `a9a300a43b4724eee2abe7c18ceb26768d0ab011eb0cad19d9bfd2476a24d024`
    - `model-00003-of-00005.safetensors`, `3,864,726,424` bytes, SHA-256 `111223d173e00bbee81cba1216fad28668df3476706b7fd26f4d5b50f8b3a507`
    - `model-00004-of-00005.safetensors`, `3,864,733,680` bytes, SHA-256 `ef47f634fa57d46ee134edcc09f34085a47da1e16c12a2abe0d67118be6d72ed`
    - `vocab.json`, `2,776,833` bytes, SHA-256 `ca10d7e9fb3ed18575dd1e277a2579c16d108e32f27439684afa0e10b1440910`
    - `merges.txt`, `1,671,839` bytes, SHA-256 `599bab54075088774b1733fde865d5bd747cbcc7a547c5bc12610e874e26f5e3`
  - **Text encoder 2 (`clip_text_encoder`, `clip_vocab`, `clip_merges`)**:
    [openai/clip-vit-large-patch14](https://huggingface.co/openai/clip-vit-large-patch14) by
    OpenAI, **MIT** ([github.com/openai/CLIP](https://github.com/openai/CLIP/blob/main/LICENSE)),
    revision `32bd64288804d66eefd0ccbe215aa642df71cc41` (only the `text_model.*` text tower is
    loaded; the Hugging Face model card has no license tag, and its "Out-of-Scope Use Cases"
    section is the authors' guidance on use; the weights are released under the MIT license in
    [github.com/openai/CLIP](https://github.com/openai/CLIP/blob/main/LICENSE)):
    - `model.safetensors`, `1,710,540,580` bytes, SHA-256 `a2bf730a0c7debf160f7a6b50b3aaf3703e7e88ac73de7a314903141db026dcb`
    - `vocab.json`, `961,143` bytes, SHA-256 `3f0c4f7d2086b61b38487075278ea9ed04edb53a03cbb045b86c27190fa8fb69`
    - `merges.txt`, `524,619` bytes, SHA-256 `9fd691f7c8039210e0fced15865466c65820d09b63988b0174bfe25de299051a`
  - **VAE (`vae`)**:
    [FLUX.1-schnell](https://huggingface.co/black-forest-labs/FLUX.1-schnell) AutoencoderKL by
    Black Forest Labs, **Apache-2.0**, pinned to the exact same `flux1_schnell_vae.safetensors`
    used by Kandinsky ImageSR 2.0
    ([kandinskylab/Kandinsky-ImageSR-2.0](https://huggingface.co/kandinskylab/Kandinsky-ImageSR-2.0),
    revision `7b97cf49816622f60b1b5282dab0e1d24b553171/vae/diffusion_pytorch_model.safetensors`,
    `167,666,902` bytes, SHA-256 `f5b59a26851551b67ae1fe58d32e76486e1e812def4696a4bea97f16604d40a3`).
    LocalSR does not download or ship the I2I repository's `vae/` (whose `config.json` names
    `black-forest-labs/FLUX.1-dev`).
  - Attribution is required (Apache-2.0 components), commercial use is allowed, no terms gate.

### WindowSeat (`windowseat_q4`, `windowseat_q3`, `windowseat_q2`)

The models of the Reflections step (Labs) are entries of kind `step_model` in the same catalog,
never models to edit with. They are LocalSR's own files, a modified derivative of two
Apache-2.0 works:

- [WindowSeat reflection removal v1.0](https://huggingface.co/huawei-bayerlab/windowseat-reflection-removal-v1-0)
  by Daniyar Zakarin, Thiemo Wandel, Anton Obukhov and Dengxin Dai (HUAWEI Bayer Lab), a LoRA
  and a text embedding, Apache-2.0, revision `c1f59ca02bff68535c976e5e17147b3d9323309e`. Paper:
  "Reflection Removal through Efficient Adaptation of Diffusion Transformers" (CVPR 2026
  Workshops, arXiv:2512.05000). Code: [huawei-bayerlab/windowseat-reflection-removal](https://github.com/huawei-bayerlab/windowseat-reflection-removal)
  (Apache-2.0).
- [Qwen-Image-Edit-2509](https://huggingface.co/Qwen/Qwen-Image-Edit-2509) by Qwen,
  Apache-2.0, revision `d3968ef930e841f4c73640fb8afa3b306a78167e`.

LocalSR merged the LoRA into the base transformer in 32-bit float
(W + (128 / 128) · B · A for its 723 modules) and quantised the result to three GGUF mixes:

| Model | File | Size | SHA-256 |
| --- | --- | --- | --- |
| `windowseat_q4` | `windowseat-2509-Q4_K_M-mix.gguf` | 13,217,361,824 | `3f46d2562e7cc6cdd18f68d79ffd03a52d3a1237b9d691eb5210bbf784f622bc` |
| `windowseat_q3` | `windowseat-2509-Q3_K-mix-imat.gguf` | 9,947,672,032 | `f5e6f026a226ad77d1316b7fef0683a5dee94ccb034ac81f26e9e69328d43c68` |
| `windowseat_q2` | `windowseat-2509-Q2_K-mix-imat.gguf` | 7,682,452,576 | `6d039a753bbe5c5056e6de4da36e567082cd6f2b0b5404c2fc0fbe7042e42dff` |

Each mix starts from a Q8_0 GGUF of the merge and is converted with `sd-cli -M convert` and
tensor-type rules: Q4 is Q4_K with the value projections, the last feed-forward layer and blocks
0 and 59 at Q6_K and blocks 1 and 58 at Q5_K; Q3 (Q3_K) and Q2 (Q2_K) keep those two or one
steps lower and use an importance matrix collected on eight CC0 photo tiles (not the test
photos). `norm_out`, `proj_out` and the time embedding stay BF16 in all three. The authors' text embedding (`prompt_embeds`, 338 tokens of 3584 values) is stored as
`windowseat_prompt_embeds.sdcond` (4,845,592 bytes, SHA-256
`0f6d8ac1e6c26a5da3563173280ccf1b31f9e51a8f09b76f05e2bfdd29745e5b`; magic `SDCOND1\0`, the two
sizes as 64-bit integers, then the values as little-endian float32, token by token). Every size
also uses the Qwen Image VAE of the edit bundles (Comfy-Org, Apache-2.0).

The files are hosted in the `windowseat/` folder of
[HerRei/localsr-models](https://huggingface.co/HerRei/localsr-models) at the revision named by
`LOCALSR_MODELS_REVISION` in `scripts/refresh_edit_catalog.py`, with the Apache-2.0 license
text and a NOTICE that names the two works, their authors and revisions, and states that the
files were merged and quantised by LocalSR. Attribution is required, commercial use is allowed.
According to the paper, WindowSeat was trained on the authors' own rendered scenes together
with photos from COCO and academic reflection-removal datasets, which carry their own terms;
LocalSR has not re-checked those.

Editing weights are optional downloads, verified like every other model and never included in
installers.

## Planned 0.8.0 models (coming soon; no weights yet)

The licence named for a planned model is the planned licence: the final terms are the ones
published with the weights.

The catalog lists the planned 0.8.0 models with `availability: "coming_soon"` so the model
library can show what is in development before any weights pass their blind tests. None of
these entries has a published download URL, byte size, or SHA-256 yet; the engine refuses to
download or run them in normal jobs until real weights are trained, cleared, and pinned.

- **LocalSR Dust v3 (`localsr_dust_v3`)** — 1× dust and scratch detector/fill for Dust & scratches
  (planned U-Net / DINOv2-Dust), planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
- **LocalSR Text v3 (`localsr_text_v3`)** — text restoration for the Text step (planned PULSE /
  NAFNet-TextSR, 2×–4×), planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
- **LocalSR Scans S & M (`localsr_scans_s_x4_v1`, `localsr_scans_m_x4_v1`) and Descreen (`localsr_descreen_x1`)** —
  ×4 scan upscalers (PULSE 64×8 and 96×12) and a 1× print-scan halftone descreener
  (`NAFNet-Descreen-DCT`), planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
- **LocalSR Manga, CGI & Art, Deblur and Reflections (`localsr_manga_x4`, `localsr_cgi_art_x4`, `localsr_deblur_x1`, `localsr_reflections_x1`)** —
  black-and-white manga and comic upscaler (RealPLKSR, 2× and 4×), a 4× upscaler for 3D renders,
  cel art and UI screenshots (RealPLKSR), a 1× defocus and camera-shake deblur model
  (Restormer-FiLM) and a 1× glass-reflection remover, planned under PolyForm Shield 1.0.0 in
  `HerRei/localsr-app-models`. No weights yet.
- **LocalSR Colour v2 (`localsr_colour_v2`)** — 1× black-and-white photo colourisation (`DDColor`),
  planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models` with the same output/notice
  terms as `localsr_faces_x1` and `localsr_diagnosis_v2`. No weights yet.
- **LocalSR Face Realistic (`localsr_face_realistic_x1`)** — Stage 2 realistic face restoration
  (~30M pure-conv, 512 px aligned face crops) for the Faces step, planned under PolyForm Shield
  1.0.0 in `HerRei/localsr-app-models`. No weights yet.
- **LocalSR Astro Denoise & Astro Deconvolution (`localsr_astro_denoise_x1`, `localsr_astro_deconv_x1`)** —
  linear-light 1× astrophotography denoiser (`AstroDenoise-NAFNet`, 18.01M parameters) and star PSF
  deconvolution (`AstroDeconv-NAFNet`, 21.73M parameters) for 32-bit FITS masters and nightscapes,
  planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
- **LocalSR RAW Bayer, RAW X-Trans & RAW Linear (`localsr_raw_bayer_x1`, `localsr_raw_xtrans_x1`, `localsr_raw_linear_x1`)** —
  sensor-space and linear-light 1× RAW denoise models (`RAW-NAFNet` 2×2 Bayer 28.02M,
  6×6 X-Trans 21.75M, and linear) writing Linear DNG output, planned under PolyForm Shield 1.0.0 in
  `HerRei/localsr-app-models`. No weights yet.
- **Planned temporal video models (in `video_models`):**
  - **LocalSR Video Denoise (`localsr_video_denoise`)** — 1× temporal video denoiser
    (`Gated Shift-NAFNet`, 7-frame window, 6.45M parameters), planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
  - **LocalSR Video SR ×2 & ×4 (`localsr_vsr_x2`, `localsr_vsr_x4`)** — 2× and 4× multi-frame
    temporal video upscalers (`Gated Shift-PLK-U`, 7-frame window, ~10.3M parameters), planned under
    PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
  - **LocalSR Deint Clean & Analog VHS/DVD (`localsr_deint_clean`, `localsr_analog_vhs_dvd`)** —
    1× parity-aware neural bob-deinterlacer (`Shift-NAFNet`, 5-field window, 3.62M parameters) and
    analog VHS/MiniDV/DVD restorer (7-field window, 5.56M parameters), planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
  - **LocalSR Video Flicker Fix (`localsr_video_flicker`)** — 1× post-upscale temporal flicker-fix
    pass (`TemporalFix / BC2`, 4-frame window), planned under PolyForm Shield 1.0.0 in `HerRei/localsr-app-models`. No weights yet.
