import { effectiveSettings } from './ownSettings';
import type { EditPlacement, EditSpeed, MediaItem, TaskKind, UiSettings } from './types';

export interface EditStartIdentity {
  modelId: string;
  prompt: string;
  maxDimension: number;
  speed: EditSpeed;
  steps: number;
  seed: number;
  thenUpscale: boolean;
  thenScale: 2 | 3 | 4 | null;
  referenceIds: string[];
  expand?: { left: number; top: number; right: number; bottom: number } | null;
  userLoras?: { id: string; weight: number }[];
  textEncoder: EditPlacement;
  vae: EditPlacement;
  vramLimitMb: number;
  allowAnySize: boolean;
  allowOverMinimum: boolean;
}

export interface CapturedStartIntent {
  readonly batch: boolean;
  readonly task: TaskKind | '';
  readonly targetIds: readonly string[];
  readonly settingsKey: string;
}

export type StartIntentMismatch = 'targets' | 'settings' | null;

export interface CaptureStartIntentArgs {
  batch: boolean;
  targetIds: readonly string[];
  sharedSettings: UiSettings;
  selectedMedia: MediaItem | undefined;
  media: readonly MediaItem[];
  edit?: EditStartIdentity | null;
}

export function sameOrderedIds(a: readonly string[], b: readonly string[]): boolean {
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

/** Match the host's serde defaults for the optional fields of a target size. */
function targetSizeIdentity(size: UiSettings['target_size']) {
  return size
    ? {
        ...size,
        pixels: size.pixels ?? 0,
        width: size.width ?? 0,
        height: size.height ?? 0,
        unit: size.unit ?? '',
        ppi: size.ppi ?? null,
      }
    : null;
}

/** Object property order can change on a host round trip; array order still matters. */
function stringifySettings(settings: object): string {
  return JSON.stringify(settings, (_key, value: unknown) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return value;
    const object = value as Record<string, unknown>;
    return Object.fromEntries(
      Object.keys(object)
        .sort()
        .map((key) => [key, object[key]]),
    );
  });
}

/**
 * Capture the requested scope, ordered target IDs, and job-relevant settings/prompt identity
 * at the moment Start is clicked so deferred or asynchronous admission cannot silently run on
 * different files or settings.
 */
export function captureStartIntent(args: CaptureStartIntentArgs): CapturedStartIntent {
  const { batch, sharedSettings, selectedMedia, media, edit } = args;
  const targetIds = [...args.targetIds];
  const outputLocation = sharedSettings.output_location ?? 'folder';
  // Ask mode updates `output_directory` during `pickStartFolder()`, so keep the mode rather than
  // the last-picked directory in the identity key.
  const outputDirectory = outputLocation === 'ask' ? '' : sharedSettings.output_directory;
  const outputNamePattern = sharedSettings.output_name_pattern ?? '';

  if (sharedSettings.task === 'edit') {
    const settingsKey = JSON.stringify({
      task: 'edit',
      outputLocation,
      outputDirectory,
      outputNamePattern,
      edit: edit
        ? {
            modelId: edit.modelId,
            prompt: edit.prompt.trim(),
            maxDimension: edit.maxDimension,
            speed: edit.speed,
            steps: edit.steps,
            seed: edit.seed,
            thenUpscale: edit.thenUpscale,
            thenScale: edit.thenScale,
            referenceIds: [...edit.referenceIds],
            ...(edit.expand ? { expand: edit.expand } : {}),
            ...(edit.userLoras?.length
              ? { userLoras: edit.userLoras.map((lora) => ({ id: lora.id, weight: lora.weight })) }
              : {}),
            textEncoder: edit.textEncoder,
            vae: edit.vae,
            vramLimitMb: edit.vramLimitMb,
            allowAnySize: edit.allowAnySize,
            allowOverMinimum: edit.allowOverMinimum,
          }
        : null,
      ...(edit?.thenUpscale
        ? {
            output_format: sharedSettings.output_format,
            output_bit_depth: sharedSettings.output_bit_depth ?? 8,
            photo_bit_depth: sharedSettings.photo_bit_depth ?? 'auto',
            jpeg_quality: sharedSettings.jpeg_quality,
            preserve_metadata: sharedSettings.preserve_metadata,
          }
        : {}),
    });
    return {
      batch,
      task: sharedSettings.task,
      targetIds,
      settingsKey,
    };
  }

  const base =
    batch || targetIds.length > 1
      ? sharedSettings
      : effectiveSettings(sharedSettings, selectedMedia);
  const mediaById = new Map(media.map((item) => [item.id, item]));
  const perTargetOwnSettings =
    batch || targetIds.length > 1
      ? targetIds.map((id) => {
          const own = mediaById.get(id)?.own_settings;
          return own
            ? {
                ...own,
                step_stages: own.step_stages ?? [],
                primary_params: own.primary_params ?? null,
                target_size: targetSizeIdentity(own.target_size),
              }
            : null;
        })
      : null;

  const settingsKey = stringifySettings({
    task: base.task,
    video_task: base.video_task ?? 'upscale',
    selected_model_id: base.selected_model_id,
    selected_video_model_id: base.selected_video_model_id,
    custom_model_path: base.custom_model_path,
    allow_unsafe_pickle_model: base.allow_unsafe_pickle_model,
    quality: base.quality,
    content: base.content,
    fixes: base.fixes,
    fix_stages: base.fix_stages,
    step_stages: base.step_stages ?? [],
    primary_params: base.primary_params ?? null,
    output_scale: base.output_scale,
    target_size: targetSizeIdentity(base.target_size),
    outputLocation,
    outputDirectory,
    outputNamePattern,
    output_format: base.output_format,
    output_bit_depth: base.output_bit_depth ?? 8,
    photo_bit_depth: base.photo_bit_depth ?? 'auto',
    fits_stretch: base.fits_stretch ?? 'auto',
    preserve_metadata: base.preserve_metadata,
    jpeg_quality: base.jpeg_quality,
    // The engine may resolve Automatic to a different device during startup.
    device_id: base.automatic_device ? 'auto' : base.device_id,
    tile_size: base.tile_size,
    halo: base.halo,
    precision: base.precision,
    safe_memory: base.safe_memory,
    neural_engine: base.neural_engine ?? true,
    speed_mode: base.speed_mode ?? 'balanced',
    low_priority: Boolean(base.low_priority),
    deflicker: base.deflicker,
    deflicker_window: base.deflicker_window,
    video_hdr_mode: base.video_hdr_mode ?? 'tone_map',
    video_target_resolution: base.video_target_resolution ?? 0,
    video_low_memory: base.video_low_memory ?? true,
    video_container: base.video_container,
    video_codec: base.video_codec ?? 'auto',
    video_bit_depth: base.video_bit_depth ?? 8,
    video_av1_film_grain: Boolean(base.video_av1_film_grain),
    video_crf: base.video_crf,
    external_ffmpeg_path: base.external_ffmpeg_path ?? '',
    video_interpolation: base.video_interpolation ?? 'off',
    video_interpolation_order: base.video_interpolation_order ?? 'after_upscale',
    video_slow_motion: Boolean(base.video_slow_motion),
    video_clean_audio: Boolean(base.video_clean_audio),
    video_audio_model: base.video_audio_model ?? '',
    perTargetOwnSettings,
  });

  return {
    batch,
    task: sharedSettings.task,
    targetIds,
    settingsKey,
  };
}

export function validateStartIntent(
  captured: CapturedStartIntent,
  current: CapturedStartIntent,
): StartIntentMismatch {
  if (captured.batch !== current.batch || !sameOrderedIds(captured.targetIds, current.targetIds)) {
    return 'targets';
  }
  if (captured.task !== current.task || captured.settingsKey !== current.settingsKey) {
    return 'settings';
  }
  return null;
}

export interface StartAttempt {
  readonly id: number;
  readonly count: number;
  readonly intent: CapturedStartIntent | null;
  cancelled: boolean;
  submitting: boolean;
  submitted: boolean;
  cancelForwarded: boolean;
  finished: boolean;
}

let nextStartAttemptId = 1;

export function createStartAttempt(
  count: number,
  intent: CapturedStartIntent | null,
): StartAttempt {
  return {
    id: nextStartAttemptId++,
    count,
    intent,
    cancelled: false,
    submitting: false,
    submitted: false,
    cancelForwarded: false,
    finished: false,
  };
}

/**
 * Mark an admission attempt as cancelled. Returns `true` when submission already succeeded
 * and host cancellation has not yet been forwarded.
 */
export function cancelStartAttempt(attempt: StartAttempt): boolean {
  if (attempt.finished) return false;
  attempt.cancelled = true;
  return attempt.submitted && !attempt.cancelForwarded;
}

/** Enter the host submission IPC if the attempt has not been cancelled or finished. */
export function beginAttemptSubmission(attempt: StartAttempt): boolean {
  if (attempt.cancelled || attempt.finished) return false;
  attempt.submitting = true;
  return true;
}

/**
 * Record that the host submission IPC resolved. Returns `true` if cancellation was requested
 * while the IPC was in flight and has not yet been forwarded to the host.
 */
export function completeAttemptSubmission(attempt: StartAttempt): boolean {
  attempt.submitting = false;
  attempt.submitted = true;
  return attempt.cancelled && !attempt.cancelForwarded;
}

/** Record that the host submission IPC rejected without admitting jobs. */
export function failAttemptSubmission(attempt: StartAttempt): void {
  attempt.submitting = false;
}

/** Claim the single host cancellation forward for a cancelled, submitted attempt. */
export function claimAttemptCancelForward(attempt: StartAttempt): boolean {
  if (!attempt.cancelled || !attempt.submitted || attempt.cancelForwarded) return false;
  attempt.cancelForwarded = true;
  return true;
}

/** Mark host cancellation as already handled (e.g. via normal active-queue cancellation). */
export function markAttemptCancelHandled(attempt: StartAttempt | null): void {
  if (attempt) attempt.cancelForwarded = true;
}

/** True while an attempt has an in-flight submission or pending host cancellation forward. */
export function isAttemptSettling(attempt: StartAttempt | null): boolean {
  if (!attempt || attempt.finished) return false;
  return attempt.submitting || (attempt.cancelled && attempt.submitted && !attempt.cancelForwarded);
}
