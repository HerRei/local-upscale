import { exceedsModelScale, FIX_LABELS, fixesOf } from './plan';
import { formatDuration } from './format';
import { describeTarget } from './targetSize';
import type { CatalogModel, TrialEstimate, UiSettings } from './types';

/** Why a model cannot join "Try others…" with the shown settings; '' when it can. */
export function trialIncompatibility(model: CatalogModel, settings: UiSettings): string {
  if (!model.installed) return 'Not installed';
  if (model.terms_acceptance_required) return 'Requires license confirmation';
  if (settings.task === 'upscale' && exceedsModelScale(settings, model.native_scale))
    return `Cannot keep ${settings.output_scale}×`;
  // With several fixes Restore's model is the last one.
  const chip = settings.fix_stages.at(-1)?.fix;
  if (settings.task === 'denoise' && chip && !fixesOf(model).includes(chip))
    return `Does not fix ${FIX_LABELS[chip]}`;
  return '';
}

/** A total only when every model was measured; otherwise the known part and the unknown names. */
export function trialTime(estimates: TrialEstimate[]): string {
  const unknown = estimates.filter((estimate) => estimate.seconds === null);
  const seconds = estimates.reduce((total, estimate) => total + (estimate.seconds ?? 0), 0);
  if (!unknown.length) return `≈ ${formatDuration(seconds)} in total`;
  const names = unknown.map((estimate) => estimate.model_label).join(', ');
  return seconds > 0
    ? `≈ ${formatDuration(seconds)} measured · not yet measured for ${names}`
    : `Time not yet measured for ${names}`;
}

/** The settings every model keeps, as the plan card shows them. */
export function keptTrialSettings(settings: UiSettings): string {
  const scale =
    settings.task === 'denoise'
      ? '1×'
      : settings.task === 'upscale' && settings.target_size
        ? describeTarget(settings.target_size)
        : `${settings.output_scale}×`;
  const fixes = settings.fixes
    .filter((fix): fix is Exclude<typeof fix, 'faces'> => fix !== 'faces')
    .map((fix) => `${FIX_LABELS[fix]} fix`);
  return [scale, ...fixes, settings.output_format.toUpperCase()].join(', ');
}
