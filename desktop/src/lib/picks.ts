import { available } from './comingSoon';
import { chooseFixModel, fixSlot } from './fixStages';
import {
  choosePresetModel,
  effectiveVideoTask,
  isRestoreTask,
  presetSlot,
  type PlanStage,
} from './plan';
import type { AppSnapshot, CatalogModel, DeviceInfo, FixKind, UiSettings } from './types';

type FixName = Exclude<FixKind, 'faces'>;

/** One thing a pick can be for: a fix, or the upscaler. */
export type PickKey = FixName | 'upscaler';

/**
 * Models chosen in a row's list for this job, while Quick or Best is pressed. They live in the
 * window only and are never saved: the resolver reads them like pins.
 */
export interface SessionPicks {
  fixes: Partial<Record<FixName, string>>;
  upscaler?: string;
}

export const NO_PICKS: SessionPicks = { fixes: {} };

/** What ends a pick, as the spec lists them. */
export type PickEvent =
  | { type: 'quality' }
  | { type: 'reset' }
  | { type: 'unticked'; fix: FixName }
  | { type: 'content' };

export interface ChangedPick {
  key: PickKey;
  /** The picked model, which the plan uses. */
  model: CatalogModel;
  /** What the pressed preset would use with the saved pins; absent when it has none. */
  preset: CatalogModel | undefined;
}

type PinSettings = Pick<UiSettings, 'quality' | 'task' | 'content' | 'video_task' | 'preset_pins'>;

/**
 * The saved pins with the picks laid over the slots of the pressed quality: a fix pick over
 * that fix's slot, the upscaler's over this task's and content's slot. Neither segment
 * pressed (`custom`) takes no picks, and nothing here is written back to the settings.
 */
export function pinsFor(settings: PinSettings, picks: SessionPicks): Record<string, string> {
  const quality = settings.quality;
  if (quality !== 'quick' && quality !== 'best') return settings.preset_pins;
  const pins = { ...settings.preset_pins };
  for (const [fix, id] of Object.entries(picks.fixes) as [FixName, string | undefined][]) {
    if (id) pins[fixSlot(fix, quality)] = id;
  }
  if (picks.upscaler && settings.task && !isRestoreTask(settings)) {
    pins[presetSlot(settings.task, settings.content, quality)] = picks.upscaler;
  }
  return pins;
}

/** The pick for this fix or the upscaler is made, replacing an earlier one. */
export function withPick(picks: SessionPicks, key: PickKey, modelId: string): SessionPicks {
  return key === 'upscaler'
    ? { ...picks, upscaler: modelId }
    : { ...picks, fixes: { ...picks.fixes, [key]: modelId } };
}

/** The same picks without the one for this fix or the upscaler. */
export function withoutPick(picks: SessionPicks, key: PickKey): SessionPicks {
  if (key === 'upscaler') {
    const { upscaler, ...rest } = picks;
    void upscaler;
    return rest;
  }
  const { [key]: dropped, ...fixes } = picks.fixes;
  void dropped;
  return { ...picks, fixes };
}

/**
 * The picks left after the event: a Quality press and Reset forget them all, unticking a fix
 * forgets that fix's, and a change of Content forgets the upscaler's.
 */
export function clearedOn(picks: SessionPicks, event: PickEvent): SessionPicks {
  switch (event.type) {
    case 'quality':
    case 'reset':
      return NO_PICKS;
    case 'unticked':
      return withoutPick(picks, event.fix);
    case 'content':
      return withoutPick(picks, 'upscaler');
  }
}

/**
 * The picks that are in the plan and differ from what the pressed preset would choose with
 * the saved pins alone. A pick the resolver did not use (the plan has another model there),
 * a pick equal to the preset's model and a saved pin by itself are not counted, so the count
 * and Reset always speak of the same rows.
 */
export function changedPicks(
  snapshot: AppSnapshot,
  settings: PinSettings,
  plan: readonly PlanStage[],
  picks: SessionPicks,
  device?: DeviceInfo,
): ChangedPick[] {
  const quality = settings.quality;
  if ((quality !== 'quick' && quality !== 'best') || !settings.task || settings.task === 'edit') {
    return [];
  }
  const byId = (id: string | undefined): CatalogModel | undefined =>
    id ? available(snapshot.catalog.models).find((model) => model.model_id === id) : undefined;
  const changed: ChangedPick[] = [];
  for (const stage of plan) {
    if (stage.role !== 'fix' || !stage.fix || !stage.model) continue;
    const picked = picks.fixes[stage.fix];
    if (!picked || stage.model.model_id !== picked) continue;
    const preset = chooseFixModel(snapshot, stage.fix, quality, settings.preset_pins, device);
    if (preset?.model_id !== picked) changed.push({ key: stage.fix, model: stage.model, preset });
  }
  const primary = plan.find((stage) => stage.role === 'primary');
  if (picks.upscaler && primary?.model?.model_id === picks.upscaler && !isRestoreTask(settings)) {
    const preset = choosePresetModel(
      snapshot,
      settings.task,
      quality,
      settings.content,
      settings.preset_pins,
      effectiveVideoTask(settings),
      device,
    );
    const model = byId(picks.upscaler);
    if (model && preset?.model_id !== picks.upscaler) {
      changed.push({ key: 'upscaler', model, preset });
    }
  }
  return changed;
}
