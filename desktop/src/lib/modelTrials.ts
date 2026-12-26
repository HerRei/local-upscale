import { formatDuration } from './format';
import { formatNumber, translate, type Translator } from './i18n';
import { fixLabel } from './modelCopy';
import { exceedsModelScale, fixesOf } from './plan';
import { describeTarget } from './targetSize';
import type { CatalogModel, TrialEstimate, UiSettings } from './types';

/** Why a model cannot join "Try others…" with the shown settings; '' when it can. */
export function trialIncompatibility(
  model: CatalogModel,
  settings: UiSettings,
  tr: Translator = translate,
): string {
  if (!model.installed) return tr('engine.meta.notInstalled');
  if (model.terms_acceptance_required) return tr('modelLibrary.trials.requiresLicense');
  if (settings.task === 'upscale' && exceedsModelScale(settings, model.native_scale)) {
    return tr('modelLibrary.trials.cannotKeepScale', {
      scale: formatNumber(settings.output_scale, { useGrouping: false }),
    });
  }
  // With several fixes Restore's model is the last one.
  const chip = settings.fix_stages.at(-1)?.fix;
  if (settings.task === 'denoise' && chip && !fixesOf(model).includes(chip)) {
    return tr('modelLibrary.trials.doesNotFix', { fix: fixLabel(chip, tr) });
  }
  return '';
}

/** A total only when every model was measured; otherwise the known part and the unknown names. */
export function trialTime(estimates: TrialEstimate[], tr: Translator = translate): string {
  const unknown = estimates.filter((estimate) => estimate.seconds === null);
  const seconds = estimates.reduce((total, estimate) => total + (estimate.seconds ?? 0), 0);
  if (!unknown.length) {
    return tr('modelLibrary.trials.timeAllKnown', { duration: formatDuration(seconds) });
  }
  const names = unknown.map((estimate) => estimate.model_label).join(', ');
  return seconds > 0
    ? tr('modelLibrary.trials.timePartial', { duration: formatDuration(seconds), names })
    : tr('modelLibrary.trials.timeNoneKnown', { names });
}

/** The settings every model keeps, as the plan card shows them. */
export function keptTrialSettings(settings: UiSettings, tr: Translator = translate): string {
  const scale =
    settings.task === 'denoise'
      ? '1×'
      : settings.task === 'upscale' && settings.target_size
        ? describeTarget(settings.target_size)
        : `${formatNumber(settings.output_scale, { useGrouping: false })}×`;
  const fixes = settings.fixes
    .filter((fix): fix is Exclude<typeof fix, 'faces'> => fix !== 'faces')
    .map((fix) => tr('modelLibrary.trials.fixLabel', { fix: fixLabel(fix, tr) }));
  return [scale, ...fixes, settings.output_format.toUpperCase()].join(', ');
}
