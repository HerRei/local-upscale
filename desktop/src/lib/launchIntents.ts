import type { AppSnapshot, UiSettings } from './types';

export type AutoStartVerdict = 'wait' | 'missing' | 'drop' | 'ready';

interface AutoStartNotice {
  title: string;
  message: string;
}

interface AutoStartVerdictResult {
  verdict: AutoStartVerdict;
  notice?: AutoStartNotice;
}

export interface AutoStartVerdictInput {
  ids: readonly string[];
  snapshot: Pick<AppSnapshot, 'capabilities' | 'media' | 'runtime' | 'settings'>;
  task: UiSettings['task'];
  ffmpegNotice: boolean;
  modelReady: boolean;
  hdrModelCompatible: boolean;
  fixesReady: boolean;
  interpolationReady: boolean;
  stepsReady: boolean;
}

/**
 * Whether `ids` can start now: `wait` (not yet), `missing` (not all in the list), `drop` (they
 * cannot start; `notice` holds the modal text when one should be shown) or `ready`.
 */
export function autoStartVerdict({
  ids,
  snapshot,
  task,
  ffmpegNotice,
  modelReady,
  hdrModelCompatible,
  fixesReady,
  interpolationReady,
  stepsReady,
}: AutoStartVerdictInput): AutoStartVerdictResult {
  if (
    snapshot.capabilities.system_ram_total === 0 &&
    !snapshot.capabilities.devices.some((device) => device.id === snapshot.settings.device_id)
  )
    return { verdict: 'wait' };
  const media = snapshot.media.filter((item) => ids.includes(item.id));
  if (media.length !== ids.length) return { verdict: 'missing' };
  if (media.some((item) => item.probe_status === 'pending')) return { verdict: 'wait' };
  if (media.some((item) => item.probe_status === 'failed')) {
    return ffmpegNotice
      ? { verdict: 'drop' }
      : {
          verdict: 'drop',
          notice: {
            title: 'Could not inspect requested media',
            message: 'At least one file could not be read, so automatic processing was cancelled.',
          },
        };
  }
  if (new Set(media.map((item) => item.kind)).size > 1) {
    return {
      verdict: 'drop',
      notice: {
        title: 'Mixed media needs two runs',
        message:
          'Images and videos use different tasks. They remain in the media list; choose one type and start it from LocalSR.',
      },
    };
  }
  if (media.some((item) => (task === 'video') !== (item.kind === 'video'))) {
    return {
      verdict: 'drop',
      notice: {
        title: 'Task does not match the requested media',
        message:
          'The files remain in LocalSR. Choose a compatible task or recipe, then start them manually.',
      },
    };
  }
  const ready =
    media.every((item) => item.probe_status === 'ready') &&
    snapshot.runtime.worker === 'ready' &&
    !snapshot.runtime.active_job_id &&
    Boolean(task) &&
    modelReady &&
    hdrModelCompatible &&
    fixesReady &&
    interpolationReady &&
    stepsReady;
  return { verdict: ready ? 'ready' : 'wait' };
}
