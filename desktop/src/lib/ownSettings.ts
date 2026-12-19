import { translate, type Translator } from './i18n';
import type { EnhanceSettings, MediaItem, MediaKind, UiSettings } from './types';

/** The exact fields of `UiSettings` that a single photo or video can keep as its own (C18). */
export const ENHANCE_SETTING_KEYS = [
  'quality',
  'content',
  'fixes',
  'preset_pins',
  'selected_model_id',
  'selected_video_model_id',
  'fix_stages',
  'step_stages',
  'primary_params',
  'output_scale',
  'target_size',
] as const;

type EnhanceSettingKey = (typeof ENHANCE_SETTING_KEYS)[number];

const ENHANCE_KEY_SET = new Set<string>(ENHANCE_SETTING_KEYS);

export interface ScopeLabels {
  all: string;
  one: string;
  noun: 'photo' | 'video' | 'file';
  plural: 'photos' | 'videos' | 'files';
}

export type OwnSettingsIncompatibleReason =
  'custom_model' | 'task' | 'video_task' | 'video_target_resolution';

/**
 * Returns the reason `patch` cannot be committed while `media` uses item-scoped settings, or
 * `null` when it is compatible with the shared settings that `EnhanceSettings` does not store.
 */
export function incompatibleOwnSettingsReason(
  shared: UiSettings,
  media: MediaItem | undefined,
  patch: Partial<UiSettings>,
): OwnSettingsIncompatibleReason | null {
  if (!media?.own_settings || shared.task === 'edit') return null;
  if (patch.task !== undefined && patch.task !== shared.task) {
    return 'task';
  }
  const effectiveTask = patch.task ?? shared.task;
  const sharedVideoTask = shared.video_task === 'denoise' ? 'denoise' : 'upscale';
  if (effectiveTask === 'video') {
    if (patch.video_task !== undefined && patch.video_task !== sharedVideoTask) {
      return 'video_task';
    }
    if (
      sharedVideoTask === 'denoise' &&
      patch.selected_video_model_id !== undefined &&
      patch.selected_video_model_id !== 'frame_by_frame'
    ) {
      return 'video_task';
    }
    if (
      patch.video_target_resolution !== undefined &&
      (patch.video_target_resolution ?? 0) !== (shared.video_target_resolution ?? 0)
    ) {
      return 'video_target_resolution';
    }
  }
  const current = effectiveSettings(shared, media);
  const nextModelId = patch.selected_model_id ?? current.selected_model_id;
  if (
    nextModelId === '__custom__' &&
    ((patch.custom_model_path !== undefined &&
      patch.custom_model_path !== shared.custom_model_path) ||
      !shared.custom_model_path)
  ) {
    return 'custom_model';
  }
  return null;
}

export function incompatibleOwnSettingsError(
  reason: OwnSettingsIncompatibleReason,
  labels: ScopeLabels,
  tr: Translator = translate,
): { title: string; message: string } {
  const bodyKey =
    reason === 'custom_model'
      ? 'enhance.scope.requiresSharedCustomModel'
      : reason === 'video_task'
        ? 'enhance.scope.requiresSharedVideoTask'
        : reason === 'video_target_resolution'
          ? 'enhance.scope.requiresSharedTargetResolution'
          : 'enhance.scope.requiresSharedTask';
  return {
    title: tr('enhance.scope.requiresSharedTitle', { all: labels.all }),
    message: tr(bodyKey, { all: labels.all }),
  };
}

/**
 * Extracts only the Enhance panel settings that belong to C18 (`EnhanceSettings`), leaving out
 * output, hardware, advanced settings, edit inputs, and task.
 */
export function enhancePart(settings: UiSettings): EnhanceSettings {
  const part: EnhanceSettings = {
    quality: settings.quality,
    content: settings.content,
    fixes: [...settings.fixes],
    preset_pins: { ...settings.preset_pins },
    selected_model_id: settings.selected_model_id,
    selected_video_model_id: settings.selected_video_model_id,
    fix_stages: structuredClone(settings.fix_stages),
    step_stages: structuredClone(settings.step_stages ?? []),
    output_scale: settings.output_scale,
    target_size: settings.target_size ? structuredClone(settings.target_size) : null,
  };
  if (settings.primary_params !== undefined) {
    part.primary_params = structuredClone(settings.primary_params);
  }
  return part;
}

/**
 * Returns the settings effective for `media`: its own Enhance settings laid over `shared` when
 * it has them, otherwise `shared` untouched.
 */
export function effectiveSettings(shared: UiSettings, media: MediaItem | undefined): UiSettings {
  const own = media?.own_settings;
  if (!own) return shared;
  return {
    ...shared,
    quality: own.quality,
    content: own.content,
    fixes: own.fixes,
    preset_pins: own.preset_pins,
    selected_model_id: own.selected_model_id,
    selected_video_model_id: own.selected_video_model_id,
    fix_stages: own.fix_stages,
    step_stages: own.step_stages ?? [],
    primary_params: own.primary_params,
    output_scale: own.output_scale,
    target_size: own.target_size ?? null,
  };
}

/** True when `patch` updates at least one field in `EnhanceSettings`. */
export function hasEnhanceKeys(patch: Partial<UiSettings>): boolean {
  for (const key of Object.keys(patch)) {
    if (ENHANCE_KEY_SET.has(key) && patch[key as EnhanceSettingKey] !== undefined) {
      return true;
    }
  }
  return false;
}

/** Splits a settings patch into its C18 Enhance fields and its shared-only fields. */
export function splitEnhancePatch(patch: Partial<UiSettings>): {
  enhance: Partial<EnhanceSettings>;
  shared: Partial<UiSettings>;
} {
  const enhance: Record<string, unknown> = {};
  const shared: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(patch)) {
    if (value === undefined) continue;
    if (ENHANCE_KEY_SET.has(key)) enhance[key] = value;
    else shared[key] = value;
  }
  return {
    enhance: enhance as Partial<EnhanceSettings>,
    shared: shared as Partial<UiSettings>,
  };
}

/** True when the media list contains both photos and videos. */
export function isMixedMedia(media: readonly MediaItem[]): boolean {
  let hasImage = false;
  let hasVideo = false;
  for (const item of media) {
    if (item.kind === 'image') hasImage = true;
    else if (item.kind === 'video') hasVideo = true;
    if (hasImage && hasVideo) return true;
  }
  return false;
}

/** Labels for the `Applies to` segmented control (W-24). */
export function scopeLabel(
  kind: MediaKind | undefined,
  mixed: boolean,
  tr: Translator = translate,
): ScopeLabels {
  if (mixed) {
    return {
      all: tr('enhance.scope.allFiles'),
      one: tr('enhance.scope.thisFile'),
      noun: 'file',
      plural: 'files',
    };
  }
  if (kind === 'video') {
    return {
      all: tr('enhance.scope.allVideos'),
      one: tr('enhance.scope.thisVideo'),
      noun: 'video',
      plural: 'videos',
    };
  }
  return {
    all: tr('enhance.scope.allPhotos'),
    one: tr('enhance.scope.thisPhoto'),
    noun: 'photo',
    plural: 'photos',
  };
}

/**
 * The `Applies to` switch shows only in `Upscale & restore` with two or more files of the open
 * item's kind (never in Edit, never with a single file).
 */
export function showScopeSwitch(
  task: UiSettings['task'],
  media: readonly MediaItem[],
  selected: MediaItem | undefined,
): boolean {
  if (!task || task === 'edit' || !selected) return false;
  if (selected.kind !== 'image' && selected.kind !== 'video') return false;
  let count = 0;
  for (const item of media) {
    if (item.kind === selected.kind) {
      count += 1;
      if (count >= 2) return true;
    }
  }
  return false;
}

export function scopeHelpText(labels: ScopeLabels, tr: Translator = translate): string {
  const key =
    labels.noun === 'video'
      ? 'enhance.scope.help.video'
      : labels.noun === 'file'
        ? 'enhance.scope.help.file'
        : 'enhance.scope.help.photo';
  return tr(key, { all: labels.all, one: labels.one });
}

export function dropOwnSettingsTitle(labels: ScopeLabels, tr: Translator = translate): string {
  const key =
    labels.noun === 'video'
      ? 'enhance.scope.dropOwnTitle.video'
      : labels.noun === 'file'
        ? 'enhance.scope.dropOwnTitle.file'
        : 'enhance.scope.dropOwnTitle.photo';
  return tr(key);
}

export function sharedAgainStatus(name: string, tr: Translator = translate): string {
  return tr('enhance.scope.sharedAgain', { name });
}
