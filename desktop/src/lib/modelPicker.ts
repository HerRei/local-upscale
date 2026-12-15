import { available } from './comingSoon';
import { formatBytes } from './format';
import { displayName, fitFor } from './plan';
import type { CatalogModel, DeviceInfo } from './types';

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
}

function notesFor(model: CatalogModel, device: DeviceInfo | undefined, scale: number): string[] {
  return [
    model.support_tier === 'labs' ? 'Labs' : '',
    model.commercial_use_allowed === false ? 'Non-commercial' : '',
    fitFor(model, device) === 'heavy' ? 'Heavy here' : '',
    model.installed ? '' : `${formatBytes(model.size_bytes)} download`,
    scale > 1 && model.native_scale > 1 && model.native_scale < scale
      ? `up to ${model.native_scale}×`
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
export function pickerOptions(input: PickerInput): PickerOption[] {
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
    const reason = tooHeavy(model) ? 'Too heavy for this device' : blocked(model);
    options.push({
      modelId: model.model_id,
      name: displayName(model),
      presets: [
        ...(model.model_id === input.quickId ? (['quick'] as const) : []),
        ...(model.model_id === input.bestId ? (['best'] as const) : []),
      ],
      role: model.role ?? '',
      notes: notesFor(model, input.device, input.scale),
      chosen: model.model_id === input.chosenId,
      disabled: Boolean(reason),
      disabledReason: reason,
      own: false,
    });
  }
  return options;
}
