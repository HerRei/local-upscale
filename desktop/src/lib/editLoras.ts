import { formatNumber, translate, type Translator } from './i18n';
import { EDIT_USER_LORAS_FEATURE, MAX_USER_LORAS } from './editing';
import type { EditModel, EditUserLora, EditUserLoraError } from './types';

export const USER_LORA_MIN_WEIGHT = 0;
export const USER_LORA_MAX_WEIGHT = 2;
export const USER_LORA_STEP = 0.05;

export function modelSupportsUserLoras(
  model: Pick<EditModel, 'runtime'> | undefined,
  features: readonly string[],
): boolean {
  return (
    Boolean(model) &&
    features.includes(EDIT_USER_LORAS_FEATURE) &&
    model?.runtime !== 'kandinsky5_i2i'
  );
}

/** Round and clamp a typed LoRA strength to the nearest 0.05 step in [0.00, 2.00]. */
export function parseLoraWeight(raw: string, fallback: number): number {
  const trimmed = raw.trim().replace(',', '.');
  if (!trimmed) return fallback;
  const parsed = Number(trimmed);
  if (!Number.isFinite(parsed)) return fallback;
  const clamped = Math.min(USER_LORA_MAX_WEIGHT, Math.max(USER_LORA_MIN_WEIGHT, parsed));
  const stepped = Math.round(clamped / USER_LORA_STEP) * USER_LORA_STEP;
  return Math.round(stepped * 100) / 100;
}

export function formatLoraWeight(weight: number): string {
  const clamped = Math.min(
    USER_LORA_MAX_WEIGHT,
    Math.max(USER_LORA_MIN_WEIGHT, Number.isFinite(weight) ? weight : 1),
  );
  return clamped.toFixed(2);
}

export function formatLoraErrorItem(error: EditUserLoraError, tr: Translator = translate): string {
  switch (error.code) {
    case 'wrong_extension':
      return tr('edit.loras.errorWrongExtension');
    case 'invalid':
      return tr('edit.loras.errorInvalid', { name: error.name });
    case 'missing':
      return tr('edit.loras.errorMissing', { name: error.name });
    case 'unreadable':
      return tr('edit.loras.errorUnreadable', { name: error.name });
    case 'duplicate':
      return tr('edit.loras.errorDuplicate', { name: error.name });
    case 'over_limit':
      return tr('edit.loras.errorOverLimit', {
        max: formatNumber(MAX_USER_LORAS, { useGrouping: false }),
      });
    default:
      return tr('edit.loras.errorUnreadable', { name: error.name });
  }
}

/** Summarize one or more skipped LoRA files cleanly without leaking directory paths. */
export function formatLoraErrors(
  errors: readonly EditUserLoraError[],
  tr: Translator = translate,
): string {
  if (errors.length === 0) return '';
  if (errors.length === 1) return formatLoraErrorItem(errors[0], tr);
  const first = formatLoraErrorItem(errors[0], tr);
  const summary = tr('edit.loras.errorMultiple', {
    count: formatNumber(errors.length, { useGrouping: false }),
  });
  return `${summary} ${first}`;
}

export function missingLoraBlockReason(
  loras: readonly EditUserLora[],
  tr: Translator = translate,
): string {
  const missing = loras.find((lora) => lora.missing);
  if (!missing) return '';
  return tr('edit.loras.errorMissing', { name: missing.name });
}
