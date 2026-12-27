import { translate, type Translator } from './i18n';
import type { CatalogManifest, EditSetup, ModelAvailability, UiSettings } from './types';

export const COMING_SOON_TIP =
  'Not released yet. A model ships in a later update only if it beats what LocalSR uses today in a blind test. The licence shown is the planned one.';

export function comingSoonTip(tr: Translator = translate): string {
  return tr('modelLibrary.comingSoon.tip');
}

type AvailabilityEntry = { availability?: ModelAvailability };

export const WINKYNET_ENGINE_FEATURE = 'image_winkynet';

export function engineSupportsImageModel(
  model: { architecture?: string | null },
  engine: { features: readonly string[] } | null | undefined,
): boolean {
  if (!engine) return true;
  if (model.architecture === 'WinkyNet') {
    return engine.features.includes(WINKYNET_ENGINE_FEATURE);
  }
  return true;
}

export function isComingSoon(model: AvailabilityEntry | null | undefined): boolean {
  return model?.availability === 'coming_soon';
}

export function available<T extends AvailabilityEntry>(models: readonly T[]): T[] {
  return models.filter((model) => !isComingSoon(model));
}

export function comingSoon<T extends AvailabilityEntry>(models: readonly T[]): T[] {
  return models.filter((model) => isComingSoon(model));
}

/**
 * Treat any stored setting that names a coming-soon stand-in as missing so
 * a saved configuration never selects or carries a model without weights.
 */
export function withStoredModels(
  settings: UiSettings,
  catalog: Pick<
    CatalogManifest,
    | 'models'
    | 'video_models'
    | 'interpolation_models'
    | 'audio_models'
    | 'photo_models'
    | 'step_downloads'
  >,
  edit?: Pick<EditSetup, 'models' | 'addons' | 'step_models'>,
): UiSettings {
  const standInIds = new Set<string>();
  const collect = (entries: readonly ({ model_id: string } & AvailabilityEntry)[] | undefined) => {
    if (!entries) return;
    for (const entry of entries) {
      if (isComingSoon(entry)) standInIds.add(entry.model_id);
    }
  };
  collect(catalog.models);
  collect(catalog.video_models);
  collect(catalog.interpolation_models);
  collect(catalog.audio_models);
  collect(catalog.photo_models);
  collect(catalog.step_downloads);
  collect(edit?.models);
  collect(edit?.addons);
  collect(edit?.step_models);

  if (standInIds.size === 0) return settings;

  let changed = false;
  const next: UiSettings = { ...settings };

  if (standInIds.has(next.selected_model_id)) {
    next.selected_model_id = '';
    changed = true;
  }
  if (standInIds.has(next.selected_video_model_id)) {
    next.selected_video_model_id = 'frame_by_frame';
    changed = true;
  }
  if (standInIds.has(next.edit_model_id)) {
    next.edit_model_id = '';
    changed = true;
  }
  if (next.video_audio_model && standInIds.has(next.video_audio_model)) {
    next.video_audio_model = '';
    changed = true;
  }
  if (next.fix_stages.some((stage) => standInIds.has(stage.model_id))) {
    next.fix_stages = next.fix_stages.map((stage) =>
      standInIds.has(stage.model_id) ? { ...stage, model_id: '' } : stage,
    );
    changed = true;
  }
  if (next.step_stages?.some((stage) => stage.model_id && standInIds.has(stage.model_id))) {
    next.step_stages = next.step_stages.map((stage) => {
      if (!stage.model_id || !standInIds.has(stage.model_id)) return stage;
      const { model_id: dropped, ...rest } = stage;
      void dropped;
      return rest;
    });
    changed = true;
  }
  if (Object.values(next.preset_pins).some((id) => standInIds.has(id))) {
    const pins: Record<string, string> = {};
    for (const [slot, id] of Object.entries(next.preset_pins)) {
      if (!standInIds.has(id)) pins[slot] = id;
    }
    next.preset_pins = pins;
    changed = true;
  }

  return changed ? next : settings;
}
