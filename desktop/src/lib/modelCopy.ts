import { translate, type MessageKey, type Translator } from './i18n';
import { FIX_LABELS, STEPS } from './steps';
import type { FixKind } from './types';

interface ModelCopyKeys {
  role?: MessageKey;
  summary?: MessageKey;
  description?: MessageKey;
}

const MODEL_COPY_KEYS: Record<string, ModelCopyKeys> = {
  hat_s_x4: {
    role: 'modelCatalog.hat_s_x4.role',
    description: 'modelCatalog.hat_s_x4.description',
  },
  hat_l_x4_imagenet: {
    role: 'modelCatalog.hat_l_x4_imagenet.role',
    description: 'modelCatalog.hat_l_x4_imagenet.description',
  },
  denoise_realplksr_1x: {
    role: 'modelCatalog.denoise_realplksr_1x.role',
    description: 'modelCatalog.denoise_realplksr_1x.description',
  },
  nafnet_sidd_width64: {
    role: 'modelCatalog.nafnet_sidd_width64.role',
    description: 'modelCatalog.nafnet_sidd_width64.description',
  },
  esrgan_hfa2k_x4: {
    role: 'modelCatalog.esrgan_hfa2k_x4.role',
    description: 'modelCatalog.esrgan_hfa2k_x4.description',
  },
  realplksr_hfa2k_anime_x4: {
    role: 'modelCatalog.realplksr_hfa2k_anime_x4.role',
    description: 'modelCatalog.realplksr_hfa2k_anime_x4.description',
  },
  localsr_quick_x4_v1: {
    role: 'modelCatalog.localsr_quick_x4_v1.role',
    description: 'modelCatalog.localsr_quick_x4_v1.description',
  },
  localsr_best_x4_v1: {
    role: 'modelCatalog.localsr_best_x4_v1.role',
    description: 'modelCatalog.localsr_best_x4_v1.description',
  },
  localsr_anime_x4_v1: {
    role: 'modelCatalog.localsr_anime_x4_v1.role',
    description: 'modelCatalog.localsr_anime_x4_v1.description',
  },
  localsr_illustration_x4_v1: {
    role: 'modelCatalog.localsr_illustration_x4_v1.role',
    description: 'modelCatalog.localsr_illustration_x4_v1.description',
  },
  span_photo_x4: {
    role: 'modelCatalog.span_photo_x4.role',
    description: 'modelCatalog.span_photo_x4.description',
  },
  realplksr_nomoswebphoto_x4: {
    role: 'modelCatalog.realplksr_nomoswebphoto_x4.role',
    description: 'modelCatalog.realplksr_nomoswebphoto_x4.description',
  },
  realesrgan_x2plus: {
    role: 'modelCatalog.realesrgan_x2plus.role',
    description: 'modelCatalog.realesrgan_x2plus.description',
  },
  fbcnn_color: {
    role: 'modelCatalog.fbcnn_color.role',
    description: 'modelCatalog.fbcnn_color.description',
  },
  nafnet_gopro_deblur: {
    role: 'modelCatalog.nafnet_gopro_deblur.role',
    description: 'modelCatalog.nafnet_gopro_deblur.description',
  },
  nafnet_reds_deblur: {
    role: 'modelCatalog.nafnet_reds_deblur.role',
    description: 'modelCatalog.nafnet_reds_deblur.description',
  },
  realesrgan_x4plus: {
    role: 'modelCatalog.realesrgan_x4plus.role',
    description: 'modelCatalog.realesrgan_x4plus.description',
  },
  realesrgan_x4plus_anime_6b: {
    role: 'modelCatalog.realesrgan_x4plus_anime_6b.role',
    description: 'modelCatalog.realesrgan_x4plus_anime_6b.description',
  },
  swinir_m_real_x4_gan: {
    role: 'modelCatalog.swinir_m_real_x4_gan.role',
    description: 'modelCatalog.swinir_m_real_x4_gan.description',
  },
  scunet_color_real_psnr: {
    role: 'modelCatalog.scunet_color_real_psnr.role',
    description: 'modelCatalog.scunet_color_real_psnr.description',
  },
  bhi_dat2_real_x4: {
    role: 'modelCatalog.bhi_dat2_real_x4.role',
    description: 'modelCatalog.bhi_dat2_real_x4.description',
  },
  realwebphoto_v4_dat2_x4: {
    role: 'modelCatalog.realwebphoto_v4_dat2_x4.role',
    description: 'modelCatalog.realwebphoto_v4_dat2_x4.description',
  },
  ddcolor_modelscope: {
    role: 'modelCatalog.ddcolor_modelscope.role',
    description: 'modelCatalog.ddcolor_modelscope.description',
  },
  birefnet_general: {
    role: 'modelCatalog.birefnet_general.role',
    description: 'modelCatalog.birefnet_general.description',
  },
  migan: { role: 'modelCatalog.migan.role', description: 'modelCatalog.migan.description' },
  cidnet_lowlight: {
    role: 'modelCatalog.cidnet_lowlight.role',
    description: 'modelCatalog.cidnet_lowlight.description',
  },
  localsr_faces_x1: {
    role: 'modelCatalog.localsr_faces_x1.role',
    description: 'modelCatalog.localsr_faces_x1.description',
  },
  rawdenoise_treenet: {
    role: 'modelCatalog.rawdenoise_treenet.role',
    description: 'modelCatalog.rawdenoise_treenet.description',
  },
  rawdenoise_treenet_xtrans: {
    role: 'modelCatalog.rawdenoise_treenet_xtrans.role',
    description: 'modelCatalog.rawdenoise_treenet_xtrans.description',
  },
  localsr_diagnosis_v2: {
    role: 'modelCatalog.localsr_diagnosis_v2.role',
    description: 'modelCatalog.localsr_diagnosis_v2.description',
  },
  localsr_dust_v3: {
    role: 'modelCatalog.localsr_dust_v3.role',
    description: 'modelCatalog.localsr_dust_v3.description',
  },
  localsr_text_v3: {
    role: 'modelCatalog.localsr_text_v3.role',
    description: 'modelCatalog.localsr_text_v3.description',
  },
  localsr_scans_s_x4_v1: {
    role: 'modelCatalog.localsr_scans_s_x4_v1.role',
    description: 'modelCatalog.localsr_scans_s_x4_v1.description',
  },
  localsr_scans_m_x4_v1: {
    role: 'modelCatalog.localsr_scans_m_x4_v1.role',
    description: 'modelCatalog.localsr_scans_m_x4_v1.description',
  },
  localsr_descreen_x1: {
    role: 'modelCatalog.localsr_descreen_x1.role',
    description: 'modelCatalog.localsr_descreen_x1.description',
  },
  localsr_colour_v2: {
    role: 'modelCatalog.localsr_colour_v2.role',
    description: 'modelCatalog.localsr_colour_v2.description',
  },
  localsr_face_realistic_x1: {
    role: 'modelCatalog.localsr_face_realistic_x1.role',
    description: 'modelCatalog.localsr_face_realistic_x1.description',
  },
  localsr_astro_denoise_x1: {
    role: 'modelCatalog.localsr_astro_denoise_x1.role',
    description: 'modelCatalog.localsr_astro_denoise_x1.description',
  },
  localsr_astro_deconv_x1: {
    role: 'modelCatalog.localsr_astro_deconv_x1.role',
    description: 'modelCatalog.localsr_astro_deconv_x1.description',
  },
  localsr_raw_bayer_x1: {
    role: 'modelCatalog.localsr_raw_bayer_x1.role',
    description: 'modelCatalog.localsr_raw_bayer_x1.description',
  },
  localsr_raw_xtrans_x1: {
    role: 'modelCatalog.localsr_raw_xtrans_x1.role',
    description: 'modelCatalog.localsr_raw_xtrans_x1.description',
  },
  localsr_raw_linear_x1: {
    role: 'modelCatalog.localsr_raw_linear_x1.role',
    description: 'modelCatalog.localsr_raw_linear_x1.description',
  },
  kandinsky_imagesr_2_q8: {
    summary: 'modelCatalog.kandinsky_imagesr_2_q8.summary',
    description: 'modelCatalog.kandinsky_imagesr_2_q8.description',
  },
  kandinsky_imagesr_2_bf16: {
    summary: 'modelCatalog.kandinsky_imagesr_2_bf16.summary',
    description: 'modelCatalog.kandinsky_imagesr_2_bf16.description',
  },
  vosr_2: {
    summary: 'modelCatalog.vosr_2.summary',
    description: 'modelCatalog.vosr_2.description',
  },
  seedvr2_3b: {
    summary: 'modelCatalog.seedvr2_3b.summary',
    description: 'modelCatalog.seedvr2_3b.description',
  },
  seedvr2_3b_fp8: {
    summary: 'modelCatalog.seedvr2_3b_fp8.summary',
    description: 'modelCatalog.seedvr2_3b_fp8.description',
  },
  seedvr2_3b_q4: {
    summary: 'modelCatalog.seedvr2_3b_q4.summary',
    description: 'modelCatalog.seedvr2_3b_q4.description',
  },
  seedvr2_7b_q4: { description: 'modelCatalog.seedvr2_7b_q4.description' },
  seedvr2_7b_sharp_q4: { description: 'modelCatalog.seedvr2_7b_sharp_q4.description' },
  flashvsr_v11: {
    summary: 'modelCatalog.flashvsr_v11.summary',
    description: 'modelCatalog.flashvsr_v11.description',
  },
  kandinsky_vsr_2_q8: {
    summary: 'modelCatalog.kandinsky_vsr_2_q8.summary',
    description: 'modelCatalog.kandinsky_vsr_2_q8.description',
  },
  localsr_video_denoise: {
    summary: 'modelCatalog.localsr_video_denoise.summary',
    description: 'modelCatalog.localsr_video_denoise.description',
  },
  localsr_vsr_x2: {
    summary: 'modelCatalog.localsr_vsr_x2.summary',
    description: 'modelCatalog.localsr_vsr_x2.description',
  },
  localsr_vsr_x4: {
    summary: 'modelCatalog.localsr_vsr_x4.summary',
    description: 'modelCatalog.localsr_vsr_x4.description',
  },
  localsr_deint_clean: {
    summary: 'modelCatalog.localsr_deint_clean.summary',
    description: 'modelCatalog.localsr_deint_clean.description',
  },
  localsr_analog_vhs_dvd: {
    summary: 'modelCatalog.localsr_analog_vhs_dvd.summary',
    description: 'modelCatalog.localsr_analog_vhs_dvd.description',
  },
  localsr_video_flicker: {
    summary: 'modelCatalog.localsr_video_flicker.summary',
    description: 'modelCatalog.localsr_video_flicker.description',
  },
  rife_4_26: {
    summary: 'modelCatalog.rife_4_26.summary',
    description: 'modelCatalog.rife_4_26.description',
  },
  deepfilternet3: {
    summary: 'modelCatalog.deepfilternet3.summary',
    description: 'modelCatalog.deepfilternet3.description',
  },
  dpdfnet8_48khz_hr: {
    summary: 'modelCatalog.dpdfnet8_48khz_hr.summary',
    description: 'modelCatalog.dpdfnet8_48khz_hr.description',
  },
};

const VARIANT_KEYS: Record<string, MessageKey> = {
  Balanced: 'modelLibrary.creativity.balanced',
  Clean: 'modelCatalog.variant.clean',
  Compact: 'modelCatalog.variant.compact',
  'Full detail': 'modelCatalog.variant.fullDetail',
  'High detail': 'modelCatalog.variant.highDetail',
  Large: 'modelCatalog.variant.large',
  Light: 'modelCatalog.variant.light',
  Medium: 'modelCatalog.variant.medium',
  Small: 'modelCatalog.variant.small',
  'VHS / DVD': 'modelCatalog.variant.vhsDvd',
};

const FIX_LABEL_KEYS: Record<FixKind, MessageKey> = {
  blur: 'benchmark.role.blur',
  colour: 'benchmark.role.colour',
  faces: 'benchmark.role.faces',
  jpeg: 'modelCatalog.fix.jpeg',
  noise: 'benchmark.role.noise',
};

const STEP_LABEL_KEYS: Record<string, MessageKey> = {
  audio_denoise: 'modelCatalog.step.audioDenoise',
  blur: 'benchmark.role.blur',
  colour: 'benchmark.role.colour',
  deflicker: 'modelCatalog.step.deflicker',
  dehalo: 'modelCatalog.step.dehalo',
  deinterlace: 'modelCatalog.step.deinterlace',
  dereflect: 'modelCatalog.step.dereflect',
  edit: 'statusBar.action.edit',
  faces: 'benchmark.role.faces',
  grain: 'modelCatalog.step.grain',
  interpolate: 'modelExample.label.frameInterpolation',
  jpeg: 'modelCatalog.fix.jpeg',
  lowlight: 'modelCatalog.step.lowlight',
  noise: 'benchmark.role.noise',
  raw_denoise: 'modelCatalog.step.rawDenoise',
  remove: 'modelCatalog.step.remove',
  remove_background: 'modelCatalog.step.removeBackground',
  repair: 'modelCatalog.step.repair',
  restore: 'statusBar.action.restore',
  sdr_to_hdr: 'modelCatalog.step.sdrToHdr',
  sharpen: 'modelCatalog.step.sharpen',
  stabilise: 'modelCatalog.step.stabilise',
  temporal_denoise: 'modelCatalog.step.temporalDenoise',
  text: 'modelCatalog.step.text',
  upscale: 'statusBar.action.upscale',
  video: 'recipes.media.video',
};

/** Translated short role for a catalog model, falling back to its catalog text. */
export function modelRole(
  model: { model_id: string; role?: string | null },
  tr: Translator = translate,
): string {
  if (!model.role) return '';
  const key = MODEL_COPY_KEYS[model.model_id]?.role;
  return key ? tr(key) : model.role;
}

/** Translated short summary for a catalog model, falling back to its catalog text. */
export function modelSummary(
  model: { model_id: string; summary?: string | null },
  tr: Translator = translate,
): string {
  const raw = model.summary?.trim();
  if (!raw) return '';
  const key = MODEL_COPY_KEYS[model.model_id]?.summary;
  return key ? tr(key) : raw;
}

/** Translated description paragraph for a catalog model, falling back to its catalog text. */
export function modelDescription(
  model: { model_id: string; description?: string | null },
  tr: Translator = translate,
): string {
  if (!model.description) return '';
  const key = MODEL_COPY_KEYS[model.model_id]?.description;
  return key ? tr(key) : model.description;
}

/** Translated catalog variant label (`Small`, `Balanced`, `Full detail`), keeping numeric/quant tags intact. */
export function modelVariantLabel(
  variant: string | undefined | null,
  tr: Translator = translate,
): string {
  if (!variant) return '';
  const key = VARIANT_KEYS[variant];
  return key ? tr(key) : variant;
}

/** Translated fix label (`Noise`, `Blur`, `JPEG artifacts`, `Colour`, `Faces`). */
export function fixLabel(fix: FixKind, tr: Translator = translate): string {
  const key = FIX_LABEL_KEYS[fix];
  return key ? tr(key) : FIX_LABELS[fix];
}

/** Translated step label by step id (`Dust & scratches`, `Remove background`, ...). */
export function stepLabel(stepId: string, tr: Translator = translate): string {
  const key = STEP_LABEL_KEYS[stepId];
  if (key) return tr(key);
  return STEPS.find((step) => step.id === stepId)?.label ?? '';
}
