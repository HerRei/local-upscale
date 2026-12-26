import { translate, type MessageKey, type Translator } from './i18n';
import { CATALOGS } from './i18n/catalogs';
import { FIX_LABELS, STEPS } from './steps';
import type { FixKind } from './types';

function modelCopyKey(
  modelId: string,
  field: 'role' | 'summary' | 'description',
): MessageKey | undefined {
  const key = `modelCatalog.${modelId}.${field}`;
  return Object.prototype.hasOwnProperty.call(CATALOGS.en, key) ? (key as MessageKey) : undefined;
}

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
  const key = modelCopyKey(model.model_id, 'role');
  return key ? tr(key) : model.role;
}

/** Translated short summary for a catalog model, falling back to its catalog text. */
export function modelSummary(
  model: { model_id: string; summary?: string | null },
  tr: Translator = translate,
): string {
  const raw = model.summary?.trim();
  if (!raw) return '';
  const key = modelCopyKey(model.model_id, 'summary');
  return key ? tr(key) : raw;
}

/** Translated description paragraph for a catalog model, falling back to its catalog text. */
export function modelDescription(
  model: { model_id: string; description?: string | null },
  tr: Translator = translate,
): string {
  if (!model.description) return '';
  const key = modelCopyKey(model.model_id, 'description');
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

/** The runtime a catalog model's weights run in, for the details pane's Architecture line. */
export function modelRuntimeLabel(model: { engine_id?: string | null }): string {
  return model.engine_id === 'localsr.onnx' ? 'ONNX Runtime' : 'Spandrel';
}
