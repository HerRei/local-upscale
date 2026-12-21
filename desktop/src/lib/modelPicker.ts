import { backendDetail } from './backendText';
import { available, comingSoon, isComingSoon } from './comingSoon';
import {
  editFamilyLabel,
  editFitFor,
  editFitLabel,
  editVariantName,
  type EditMemoryPreview,
} from './editing';
import { familyOf, recommendedSizeForFamily } from './families';
import { formatBytes } from './format';
import { formatNumber, translate, type Translator } from './i18n';
import { modelRole } from './modelCopy';
import { displayName, fitFor, type Fit } from './plan';
import type { AppSnapshot, CatalogModel, CatalogVideoModel, DeviceInfo, EditModel } from './types';
import { videoModelShortName, videoModelSummary, type VideoUnavailable } from './videoEngines';

/** The most models a row's list shows. */
export const PICKER_LIMIT = 4;

export interface PickerOption {
  modelId: string;
  name: string;
  /** The presets that use this model here (the `Quick` and `Best` pills). */
  presets: ('quick' | 'best')[];
  /** What the model is good at: the catalog's `role`, or `Your own file` / `Labs`. */
  role: string;
  /** What applies, in this order: Labs, Non-commercial, Heavy here, the download, a smaller scale. */
  notes: string[];
  chosen: boolean;
  /** The model cannot be chosen: too heavy for the device, or the caller's reason. */
  disabled: boolean;
  disabledReason: string;
  /** Your own file or a bundle, which the list does not offer to choose again. */
  own: boolean;
  /** Optional inline suffix rendered after the name (` · 26 MB`, ` · soon`, ` · needs more memory`). */
  suffix?: string;
  /** Coming-soon stand-in: rendered disabled with ` · soon` and cannot be chosen. */
  soon?: boolean;
  /** Optional tooltip shown on hover (e.g. `Coming in an update.` for a stand-in). */
  title?: string;
}

/** An own file or a bundle that is the chosen model: listed first, as the library names it. */
export interface PickerOwn {
  id: string;
  name: string;
  /** `Your own file` or `Labs`. */
  line: string;
}

export interface PickerInput {
  /** The models for this slot, in the library's order (`libraryModelsForTask`). */
  models: readonly CatalogModel[];
  quickId?: string;
  bestId?: string;
  /** The model the plan uses for this slot. */
  chosenId: string;
  own?: PickerOwn;
  device: DeviceInfo | undefined;
  /** The chosen Size; a model that enlarges less says `up to N×`. 1 or 0 for a fix. */
  scale: number;
  limit?: number;
  /** A reason this model cannot be chosen here (empty when it can). */
  blocked?: (model: CatalogModel) => string;
  /** Append coming-soon stand-ins at the end as disabled ` · soon` options. */
  includeSoon?: boolean;
}

function notesFor(
  model: CatalogModel,
  device: DeviceInfo | undefined,
  scale: number,
  tr: Translator,
): string[] {
  return [
    model.support_tier === 'labs' ? tr('common.labs') : '',
    model.commercial_use_allowed === false ? tr('modelLibrary.rights.nonCommercial') : '',
    fitFor(model, device) === 'heavy' ? tr('modelSizes.fit.heavy') : '',
    model.installed ? '' : tr('modelPicker.downloadNote', { size: formatBytes(model.size_bytes) }),
    scale > 1 && model.native_scale > 1 && model.native_scale < scale
      ? tr('modelPicker.upToScale', {
          scale: formatNumber(model.native_scale, { useGrouping: false }),
        })
      : '',
  ].filter(Boolean);
}

/**
 * The models a row's list shows, at most four: the one Quick uses, the one Best uses, the
 * chosen one, then the others in the library's order that are not too heavy. A too heavy
 * model is left out unless it is the chosen one, and then it is disabled. The order is fixed
 * (Quick's, Best's, the rest in library order), so the list does not jump when one is chosen.
 * An own file or a bundle that is the chosen model comes first.
 */
export function pickerOptions(input: PickerInput, tr: Translator = translate): PickerOption[] {
  const limit = input.limit ?? PICKER_LIMIT;
  const blocked = input.blocked ?? (() => '');
  const usableModels = available(input.models);
  const byId = (id: string | undefined) => usableModels.find((model) => model.model_id === id);
  const tooHeavy = (model: CatalogModel) => fitFor(model, input.device) === 'too_heavy';
  const unavailable = (model: CatalogModel) =>
    model.model_id !== input.chosenId && (tooHeavy(model) || Boolean(blocked(model)));

  const options: PickerOption[] = [];
  if (input.own) {
    options.push({
      modelId: input.own.id,
      name: input.own.name,
      presets: [],
      role: input.own.line,
      notes: [],
      chosen: true,
      disabled: false,
      disabledReason: '',
      own: true,
    });
  }
  const room = Math.max(0, limit - options.length);

  // Which models: Quick's, Best's and the chosen one first, then the rest in library order.
  const must = [input.quickId, input.bestId, input.chosenId]
    .map(byId)
    .filter((model): model is CatalogModel => model !== undefined && !unavailable(model));
  const picked = new Set(must.map((model) => model.model_id));
  for (const model of usableModels) {
    if (picked.size >= room) break;
    if (!picked.has(model.model_id) && !unavailable(model)) picked.add(model.model_id);
  }
  // Their order: Quick's, Best's, then library order.
  const rank = (model: CatalogModel): number =>
    model.model_id === input.quickId ? -2 : model.model_id === input.bestId ? -1 : 0;
  const shown = usableModels
    .filter((model) => picked.has(model.model_id))
    .map((model, index) => ({ model, index }))
    .sort((left, right) => rank(left.model) - rank(right.model) || left.index - right.index)
    .slice(0, room);
  // The chosen model is always among them, even when the others filled the room.
  const chosen = byId(input.chosenId);
  if (chosen && !input.own && !shown.some((entry) => entry.model.model_id === chosen.model_id)) {
    shown.pop();
    shown.push({ model: chosen, index: usableModels.indexOf(chosen) });
    shown.sort((left, right) => rank(left.model) - rank(right.model) || left.index - right.index);
  }

  for (const { model } of shown) {
    const reason = tooHeavy(model) ? tr('modelLibrary.fit.tooHeavy') : blocked(model);
    options.push({
      modelId: model.model_id,
      name: displayName(model),
      presets: [
        ...(model.model_id === input.quickId ? (['quick'] as const) : []),
        ...(model.model_id === input.bestId ? (['best'] as const) : []),
      ],
      role: modelRole(model, tr),
      notes: notesFor(model, input.device, input.scale, tr),
      chosen: model.model_id === input.chosenId,
      disabled: Boolean(reason),
      disabledReason: reason,
      own: false,
    });
  }
  if (input.includeSoon) {
    const standIns = [...comingSoon(input.models)].sort((left, right) =>
      displayName(left).localeCompare(displayName(right)),
    );
    for (const model of standIns) {
      options.push({
        modelId: model.model_id,
        name: displayName(model),
        suffix: ` ${tr('modelPicker.suffixSoon')}`,
        presets: [],
        role: modelRole(model, tr),
        notes: [],
        chosen: false,
        disabled: true,
        disabledReason: '',
        own: false,
        soon: true,
        title: tr('modelPicker.comingInUpdate'),
      });
    }
  }
  return options;
}

/**
 * Shared picker options for bundle lists (temporal video models and photo bundles), with runnable
 * entries first, unavailable entries disabled with their reason, and coming-soon stand-ins last.
 */
export function bundlePickerOptions(
  bundles: readonly CatalogVideoModel[],
  chosenId: string,
  unavailableFor: (bundle: CatalogVideoModel) => VideoUnavailable | undefined,
  tr: Translator = translate,
): PickerOption[] {
  const runnable: PickerOption[] = [];
  const blocked: PickerOption[] = [];
  const standIns: PickerOption[] = [];

  for (const bundle of bundles) {
    const role = bundle.summary ? videoModelSummary(bundle, tr) : '';
    if (isComingSoon(bundle)) {
      standIns.push({
        modelId: bundle.model_id,
        name: videoModelShortName(bundle),
        suffix: ` ${tr('modelPicker.suffixSoon')}`,
        presets: [],
        role,
        notes: [],
        chosen: false,
        disabled: true,
        disabledReason: '',
        own: false,
        soon: true,
        title: tr('modelPicker.comingInUpdate'),
      });
      continue;
    }
    const unavail = unavailableFor(bundle);
    const notes = [
      bundle.support_tier === 'labs' ? tr('common.labs') : '',
      bundle.installed
        ? ''
        : tr('modelPicker.downloadNote', { size: formatBytes(bundle.total_size_bytes) }),
    ].filter(Boolean);
    const option: PickerOption = {
      modelId: bundle.model_id,
      name: videoModelShortName(bundle),
      presets: [],
      role,
      notes,
      chosen: bundle.model_id === chosenId,
      disabled: Boolean(unavail),
      disabledReason: unavail?.tag ?? '',
      own: false,
      title: unavail?.reason,
    };
    if (unavail) blocked.push(option);
    else runnable.push(option);
  }
  standIns.sort((left, right) => left.name.localeCompare(right.name));
  return [...runnable, ...blocked, ...standIns];
}

/** What the Edit model and Size lists need to judge a size (GUI check 18 Dec, item 9). */
export interface EditPickContext {
  /** Its `edit.models` are the sizes; its `capabilities` size the estimate. */
  snapshot: AppSnapshot;
  /** The device the edit runs on. */
  device: DeviceInfo | undefined;
  /** The worker's memory answers for the current settings: `undefined` without the live check,
   * empty while it runs or after it failed. */
  previews?: readonly EditMemoryPreview[];
  /** Whether an edit with this model runs Quick (its add-on counts in the recommendation). */
  quickFor?: (model: EditModel) => boolean;
}

interface EditSizeState {
  fit: Fit;
  /** Why the size cannot run here: the worker's message, else the estimate's. */
  reason: string;
  missingBytes: number;
}

/**
 * How a size fits: the worker's answer when it has one, else the estimate. A size without an
 * answer yet (the check runs, or failed with `unknown_memory`) is judged by the estimate, so the
 * lists neither disable nor move it while the check runs.
 */
function editSizeState(model: EditModel, context: EditPickContext, tr: Translator): EditSizeState {
  const answer = context.previews?.find((entry) => entry.model_id === model.model_id);
  const missingBytes = model.installed ? 0 : (answer?.missing_bytes ?? model.total_size_bytes);
  if (answer?.plan) return { fit: 'runs', reason: '', missingBytes };
  if (answer && answer.reason !== 'unknown_memory') {
    return {
      fit: 'too_heavy',
      reason: backendDetail(answer.message, tr) || editFitLabel('too_heavy', tr),
      missingBytes,
    };
  }
  const fit = editFitFor(model, context.snapshot.capabilities, context.device);
  return {
    fit,
    reason: fit === 'too_heavy' ? editFitLabel('too_heavy', tr) : '',
    missingBytes,
  };
}

/** The sizes of an Edit family, smallest download first (the catalog's order on a tie). */
export function editFamilySizes(family: string, models: readonly EditModel[]): EditModel[] {
  return available(models)
    .filter((model) => model.family === family && !model.kind && !isComingSoon(model))
    .map((model, index) => ({ model, index }))
    .sort(
      (left, right) =>
        left.model.total_size_bytes - right.model.total_size_bytes || left.index - right.index,
    )
    .map(({ model }) => model);
}

/** The size the library marks Recommended for this computer (`recommendedSizeForFamily`). */
export function editRecommendedSizeId(
  family: string,
  context: EditPickContext,
  tr: Translator = translate,
): string | undefined {
  const sizes = editFamilySizes(family, context.snapshot.edit.models);
  if (sizes.length < 2) return undefined;
  const lines = familyOf(
    sizes[0].model_id,
    context.snapshot,
    {
      onMac: context.device?.id === 'mps',
      imageFit: () => 'unknown',
      editFit: (model) => editSizeState(model, context, tr).fit,
      reflectionFit: () => 'unknown',
      reflections: [],
      videoUnavailable: {},
    },
    tr,
  );
  return recommendedSizeForFamily(lines, context.snapshot, {
    quality: 'best',
    device: context.device,
    editDevice: context.device,
    quickEditFor: context.quickFor,
  });
}

/**
 * The size of an Edit family the panel uses, for its entry in the Edit model list and when the
 * family is chosen there: the chosen size if the family is the current one, else an installed
 * size that fits, else the recommended size, else the smallest that fits (the smallest when
 * none fits).
 */
export function editFamilySize(
  family: string,
  chosenId: string,
  context: EditPickContext,
  tr: Translator = translate,
): EditModel | undefined {
  const sizes = editFamilySizes(family, context.snapshot.edit.models);
  const chosen = sizes.find((model) => model.model_id === chosenId);
  if (chosen) return chosen;
  const fitting = sizes.filter((model) => editSizeState(model, context, tr).fit !== 'too_heavy');
  const recommendedId = editRecommendedSizeId(family, context, tr);
  return (
    fitting.find((model) => model.installed) ??
    fitting.find((model) => model.model_id === recommendedId) ??
    fitting[0] ??
    sizes[0]
  );
}

/** Whether a size can be chosen here: the guard both lists and the panel's choice share. */
export function editSizeChoosable(
  model: EditModel | undefined,
  context: EditPickContext,
  tr: Translator = translate,
): boolean {
  return Boolean(
    model && !isComingSoon(model) && editSizeState(model, context, tr).fit !== 'too_heavy',
  );
}

/** `Balanced · Q4_K_M`: the size word and its quantisation, once when they are the same. */
export function editSizeLabel(model: EditModel, tr: Translator = translate): string {
  const word = editVariantName(model, tr);
  return word === model.quantization ? word : `${word} · ${model.quantization}`;
}

/**
 * Picker options for Edit models: optional custom model first, then one entry per family in
 * the catalog's order, then coming-soon stand-ins. An entry names the size it would use
 * (`editFamilySize`) and is disabled only when no size of the family fits. The order never
 * depends on the memory check, so entries stay put while its answers arrive.
 */
export function editModelPickerOptions(
  context: EditPickContext,
  chosenId: string,
  own?: PickerOwn,
  tr: Translator = translate,
): PickerOption[] {
  const options: PickerOption[] = [];
  if (own) {
    options.push({
      modelId: own.id,
      name: own.name,
      presets: [],
      role: own.line,
      notes: [],
      chosen: chosenId === own.id,
      disabled: false,
      disabledReason: '',
      own: true,
    });
  }
  const standIns: PickerOption[] = [];
  const families: string[] = [];
  for (const model of context.snapshot.edit.models) {
    if (model.kind) continue;
    if (isComingSoon(model)) {
      standIns.push({
        modelId: model.model_id,
        name: model.name || editFamilyLabel(model.family),
        suffix: ` ${tr('modelPicker.suffixSoon')}`,
        presets: [],
        role: modelRole(model, tr),
        notes: [],
        chosen: false,
        disabled: true,
        disabledReason: '',
        own: false,
        soon: true,
        title: tr('modelPicker.comingInUpdate'),
      });
      continue;
    }
    if (!families.includes(model.family)) families.push(model.family);
  }
  for (const family of families) {
    const size = editFamilySize(family, chosenId, context, tr);
    if (!size) continue;
    const state = editSizeState(size, context, tr);
    const blocked = editFamilySizes(family, context.snapshot.edit.models).every(
      (model) => editSizeState(model, context, tr).fit === 'too_heavy',
    );
    const notes = [
      state.fit === 'heavy' ? editFitLabel('heavy', tr) : '',
      state.fit === 'too_heavy' && !blocked ? state.reason : '',
      state.missingBytes > 0
        ? tr('modelPicker.downloadNote', { size: formatBytes(state.missingBytes) })
        : '',
    ].filter(Boolean);
    options.push({
      modelId: size.model_id,
      name: editFamilyLabel(family),
      presets: [],
      role: editSizeLabel(size, tr),
      notes,
      chosen: size.model_id === chosenId,
      disabled: blocked,
      disabledReason: blocked ? state.reason : '',
      own: false,
      title: blocked ? state.reason : undefined,
    });
  }
  standIns.sort((left, right) => left.name.localeCompare(right.name));
  return [...options, ...standIns];
}

/**
 * The Size list under Edit model, for a family with two or more sizes: every size smallest
 * first, named by its word with the quantisation after it; the line under it is the download
 * or `Installed`, and `Recommended` on the size recommended here. A size that cannot run here
 * is disabled with the reason. Empty for a family with one size.
 */
export function editSizePickerOptions(
  family: string,
  chosenId: string,
  context: EditPickContext,
  tr: Translator = translate,
): PickerOption[] {
  const sizes = editFamilySizes(family, context.snapshot.edit.models);
  if (sizes.length < 2) return [];
  const recommendedId = editRecommendedSizeId(family, context, tr);
  return sizes.map((model) => {
    const state = editSizeState(model, context, tr);
    const word = editVariantName(model, tr);
    const tooHeavy = state.fit === 'too_heavy';
    return {
      modelId: model.model_id,
      name: word,
      suffix: word === model.quantization ? undefined : ` ${model.quantization}`,
      presets: [],
      role: '',
      notes: [
        model.installed
          ? tr('engine.meta.installed')
          : state.missingBytes > 0
            ? tr('modelPicker.downloadNote', { size: formatBytes(state.missingBytes) })
            : '',
        state.fit === 'heavy' ? editFitLabel('heavy', tr) : '',
        model.model_id === recommendedId ? tr('modelPicker.recommended') : '',
      ].filter(Boolean),
      chosen: model.model_id === chosenId,
      disabled: tooHeavy,
      disabledReason: tooHeavy ? state.reason : '',
      own: false,
      title: tooHeavy ? state.reason : undefined,
    };
  });
}
