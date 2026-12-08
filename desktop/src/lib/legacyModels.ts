/**
 * Models grouped below the default presets in the Model library:
 * - `STRICT_FAITHFUL_MODELS`: non-inventing classical transformers (HAT-S, HAT-L) trained
 *   without generative hallucination for pixel-true archival reconstruction on clean photos.
 * - `LEGACY_MODELS`: genuinely older or superseded checkpoints kept for backwards
 *   compatibility at the bottom of lists. Never includes an active Quick or Best preset.
 */

export interface LegacyEntry {
  replacedBy: string;
  reason: string;
}

export interface StrictFaithfulEntry {
  summary: string;
}

export const STRICT_FAITHFUL_MODELS: Record<string, StrictFaithfulEntry> = {
  hat_s_x4: {
    summary:
      'Strict faithful Hybrid Attention Transformer: reconstructs detail on clean photos without inventing texture; slower than preset upscalers',
  },
  hat_l_x4_imagenet: {
    summary:
      'Largest strict faithful Hybrid Attention Transformer (6 GB memory): paired ImageNet training with zero generative hallucination on clean photos',
  },
};

export const LEGACY_MODELS: Record<string, LegacyEntry> = {
  span_photo_x4: {
    replacedBy: 'LocalSR Photo S',
    reason: 'Slower (0.09× vs 0.08×) and lower quality; kept for Benchmark v2.1',
  },
  realesrgan_x4plus: {
    replacedBy: 'LocalSR Photo M or RealPLKSR ×4',
    reason: 'Older 2021 model; 1.7–8× slower with softer fine detail',
  },
  realesrgan_x2plus: {
    replacedBy: 'LocalSR Photo M or RealPLKSR ×4',
    reason: '2–10× slower per output pixel even when resizing 4× to 2×',
  },
  swinir_m_real_x4_gan: {
    replacedBy: 'RealPLKSR ×4 NomosWebPhoto',
    reason: 'Older 2021 GAN model; 8.7× slower with no quality gain over RealPLKSR or DAT2',
  },
  realplksr_hfa2k_anime_x4: {
    replacedBy: 'ESRGAN HFA2k or Real-ESRGAN Anime 6B',
    reason: 'Softens fine lines and darkens white paper; slower than Anime 6B',
  },
  nafnet_gopro_deblur: {
    replacedBy: 'NAFNet REDS',
    reason: 'Same 272 MB size and speed; superseded by NAFNet REDS for Blur',
  },
};

export function isStrictFaithfulModel(modelId: string): boolean {
  return modelId in STRICT_FAITHFUL_MODELS;
}

export function strictFaithfulInfo(modelId: string): StrictFaithfulEntry | undefined {
  return STRICT_FAITHFUL_MODELS[modelId];
}

export function isLegacyModel(modelId: string): boolean {
  return modelId in LEGACY_MODELS;
}

export function legacyInfo(modelId: string): LegacyEntry | undefined {
  return LEGACY_MODELS[modelId];
}
