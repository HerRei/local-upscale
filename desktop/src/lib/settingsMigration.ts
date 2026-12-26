import { available, withStoredModels } from './comingSoon';
import { chooseFixModel, fitsFix } from './fixStages';
import { effectiveSettings, enhancePart } from './ownSettings';
import { choosePresetModel, isRestoreTask, photoModel, photoModelRunsAt1x } from './plan';
import { qualitySlot } from './recipes';
import { DEFAULT_FIX_ORDER } from './steps';
import type {
  AppSnapshot,
  CatalogModel,
  DeviceInfo,
  EnhanceSettings,
  MediaItem,
  UiSettings,
} from './types';

/**
 * Scrubs a single item's `own_settings` against available models and refills any empty/coming-soon
 * fix or primary model slots so loaded per-item settings never stay stuck with missing models.
 */
export function scrubbedOwnSettings(
  item: MediaItem,
  snapshot: AppSnapshot,
  presetDevice?: DeviceInfo,
): EnhanceSettings | null {
  const own = item.own_settings;
  if (!own) return null;
  const baseTask =
    item.kind === 'video' ? 'video' : snapshot.settings.task === 'denoise' ? 'denoise' : 'upscale';
  const effBefore = effectiveSettings({ ...snapshot.settings, task: baseTask }, item);
  const scrubbed = withStoredModels(effBefore, snapshot.catalog, snapshot.edit);
  let changed = scrubbed !== effBefore;
  const byId = (id: string): CatalogModel | undefined =>
    available(snapshot.catalog.models).find((model) => model.model_id === id);
  const quality = qualitySlot(scrubbed.quality);
  let nextQuality = scrubbed.quality;
  let nextSelectedModelId = scrubbed.selected_model_id;
  const nextFixes = scrubbed.fixes.filter((fix) => fix !== 'faces');
  if (nextFixes.length !== scrubbed.fixes.length) changed = true;

  let fixRefilled = false;
  const nextFixStages = scrubbed.fix_stages.map((stage) => {
    const model = byId(stage.model_id);
    if (model && fitsFix(model, stage.fix)) return stage;
    const fallback =
      chooseFixModel(
        snapshot,
        stage.fix,
        quality,
        scrubbed.preset_pins,
        presetDevice,
        scrubbed.content,
      )?.model_id ?? '';
    if (fallback !== stage.model_id) {
      changed = true;
      fixRefilled = true;
    }
    return { ...stage, model_id: fallback };
  });

  if (isRestoreTask(scrubbed)) {
    const last = nextFixStages.at(-1);
    if (last && nextSelectedModelId !== '__custom__' && nextSelectedModelId !== last.model_id) {
      nextSelectedModelId = last.model_id;
      if (nextQuality === 'custom' && fixRefilled) nextQuality = quality;
      changed = true;
    }
  } else {
    const hasTemporalVideo =
      baseTask === 'video' &&
      scrubbed.selected_video_model_id !== 'frame_by_frame' &&
      available(snapshot.catalog.video_models).some(
        (m) => m.model_id === scrubbed.selected_video_model_id,
      );
    const hasPrimary =
      nextSelectedModelId === '__custom__' ||
      Boolean(byId(nextSelectedModelId)) ||
      Boolean(photoModel(snapshot, nextSelectedModelId)) ||
      hasTemporalVideo;
    if (!hasPrimary) {
      const fallback = choosePresetModel(
        snapshot,
        baseTask,
        quality,
        scrubbed.content,
        scrubbed.preset_pins,
        scrubbed.video_task === 'denoise' ? 'denoise' : 'upscale',
        presetDevice,
      );
      if (fallback) {
        nextSelectedModelId = fallback.model_id;
        if (nextQuality === 'custom') nextQuality = quality;
        changed = true;
      }
    }
  }

  if (!changed) return null;
  return enhancePart({
    ...scrubbed,
    quality: nextQuality,
    selected_model_id: nextSelectedModelId,
    fixes: nextFixStages.map((s) => s.fix),
    fix_stages: nextFixStages,
  });
}

/** Migrate loaded Upscale 1×, no-chip video Restore, and Faces settings. */
export function normalizedSettingsPatch(snapshot: AppSnapshot): Partial<UiSettings> | null {
  const scrubbed = withStoredModels(snapshot.settings, snapshot.catalog, snapshot.edit);
  const patch: Partial<UiSettings> = {};
  let changed = false;
  if (scrubbed !== snapshot.settings) {
    Object.assign(patch, {
      selected_model_id: scrubbed.selected_model_id,
      selected_video_model_id: scrubbed.selected_video_model_id,
      video_audio_model: scrubbed.video_audio_model,
      edit_model_id: scrubbed.edit_model_id,
      fix_stages: scrubbed.fix_stages,
      step_stages: scrubbed.step_stages,
      preset_pins: scrubbed.preset_pins,
    });
    changed = true;
  }
  const working = scrubbed !== snapshot.settings ? { ...snapshot, settings: scrubbed } : snapshot;
  const current = working.settings;
  const byId = (id: string): CatalogModel | undefined =>
    available(working.catalog.models).find((model) => model.model_id === id);
  const quality = qualitySlot(current.quality);

  const cleanFixes = current.fixes.filter((fix) => fix !== 'faces');
  if (cleanFixes.length !== current.fixes.length) {
    patch.fixes = cleanFixes;
    changed = true;
  }

  const videoUpscale1x =
    current.task === 'video' &&
    (current.video_task || 'upscale') !== 'denoise' &&
    current.output_scale === 1 &&
    (current.selected_video_model_id === 'frame_by_frame' ||
      !(current.video_target_resolution ?? 0));
  // Kandinsky ImageSR has a mode of its own at the same size: Upscale at 1× stays Upscale.
  const photoUpscale1x =
    current.task === 'upscale' &&
    current.output_scale === 1 &&
    !photoModelRunsAt1x(photoModel(working, current.selected_model_id));

  if (photoUpscale1x) {
    patch.task = 'denoise';
    patch.output_scale = 1;
    const stages = current.fix_stages.map((selection) => {
      const own = byId(selection.model_id);
      if (own && fitsFix(own, selection.fix)) return selection;
      return {
        ...selection,
        model_id:
          chooseFixModel(working, selection.fix, quality, current.preset_pins)?.model_id ?? '',
      };
    });
    patch.fix_stages = stages;
    patch.fixes = stages.map((selection) => selection.fix);
    const last = stages.at(-1);
    if (last) {
      patch.selected_model_id = last.model_id;
      const lastModel = byId(last.model_id);
      if (lastModel) patch.halo = lastModel.recommended_halo;
    } else {
      const currentModel = byId(current.selected_model_id);
      if (!currentModel || currentModel.native_scale !== 1) {
        const fallback = choosePresetModel(
          working,
          'denoise',
          quality,
          current.content,
          current.preset_pins,
        );
        if (fallback) {
          patch.selected_model_id = fallback.model_id;
          patch.halo = fallback.recommended_halo;
        }
      }
    }
    changed = true;
  } else if (videoUpscale1x) {
    patch.video_task = 'denoise';
    patch.selected_video_model_id = 'frame_by_frame';
    patch.output_scale = 1;
    const stages = current.fix_stages.map((selection) => {
      const own = byId(selection.model_id);
      if (own && fitsFix(own, selection.fix)) return selection;
      return {
        ...selection,
        model_id:
          chooseFixModel(working, selection.fix, quality, current.preset_pins)?.model_id ?? '',
      };
    });
    patch.fix_stages = stages;
    patch.fixes = stages.map((selection) => selection.fix);
    const last = stages.at(-1);
    patch.selected_model_id = last ? last.model_id : '';
    if (last) {
      const lastModel = byId(last.model_id);
      if (lastModel) patch.halo = lastModel.recommended_halo;
    }
    changed = true;
  } else if (
    current.task === 'denoise' &&
    current.fix_stages.length === 0 &&
    current.selected_model_id !== '__custom__' &&
    current.selected_model_id
  ) {
    const picked = byId(current.selected_model_id);
    const fit = picked ? DEFAULT_FIX_ORDER.find((fix) => fitsFix(picked, fix)) : undefined;
    if (fit && picked) {
      patch.fix_stages = [{ fix: fit, model_id: picked.model_id }];
      patch.fixes = [fit];
      patch.halo = picked.recommended_halo;
    } else {
      patch.selected_model_id = '';
    }
    changed = true;
  } else if (current.task === 'video' && current.video_task === 'denoise') {
    const videoStages = current.fix_stages;
    const hasVideoOption =
      Boolean(current.deflicker) ||
      (current.video_interpolation ?? 'off') !== 'off' ||
      Boolean(current.video_clean_audio);
    if (
      videoStages.length === 0 &&
      current.selected_model_id !== '__custom__' &&
      (current.selected_model_id || !hasVideoOption)
    ) {
      const picked = byId(current.selected_model_id);
      const fit = picked ? DEFAULT_FIX_ORDER.find((fix) => fitsFix(picked, fix)) : undefined;
      if (fit && picked) {
        patch.fix_stages = [{ fix: fit, model_id: picked.model_id }];
        patch.fixes = [fit];
        patch.halo = picked.recommended_halo;
      } else {
        const noiseModel = chooseFixModel(working, 'noise', quality, current.preset_pins);
        patch.fix_stages = [{ fix: 'noise', model_id: noiseModel?.model_id ?? '' }];
        patch.fixes = ['noise'];
        patch.selected_model_id = noiseModel?.model_id ?? '';
        if (noiseModel) patch.halo = noiseModel.recommended_halo;
      }
      changed = true;
    }
  }

  return changed ? patch : null;
}
