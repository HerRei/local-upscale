import { isSequenceName } from './outputFormats';
import type { FfmpegPlatform } from './platform';
import type { JobRecord, MediaItem, ResultSummary } from './types';

export type TrashErrorKind = 'no_trash' | 'in_use' | 'error';

export interface TrashErrorState {
  jobId: string;
  mediaId: string;
  name: string;
  path: string;
  kind: TrashErrorKind;
  raw?: unknown;
  source?: 'outputs' | 'statusbar';
}

export const TRASH_STATUS_MS = 6_000;

export const TRASH_IN_INPUTS_REASON = 'This file is also in Inputs. Remove it there first.';
export const TRASH_IN_QUEUE_REASON = 'A job in the queue uses this file.';

const ACTIVE_JOB_STATUSES = new Set(['queued', 'starting', 'running', 'cancelling']);

function normalizePath(path: string): string {
  return path.replace(/\\/g, '/').replace(/\/+$/, '');
}

function outputMatchesInputPath(inputPath: string, outputPath: string): boolean {
  if (!inputPath || !outputPath) return false;
  const input = normalizePath(inputPath);
  const output = normalizePath(outputPath);
  if (input === output) return true;
  if (isSequenceName(output)) {
    const slash = input.lastIndexOf('/');
    if (slash > 0 && input.slice(0, slash) === output) return true;
  }
  return false;
}

/** File name for Trash labels and status messages, falling back to the path basename or model label. */
export function outputDisplayName(
  result: Pick<ResultSummary, 'output_name' | 'output_path' | 'model_label'>,
): string {
  return (
    result.output_name || result.output_path.split(/[\\/]/).pop() || result.model_label || 'file'
  );
}

/**
 * Why a listed result cannot be moved to Trash right now, or empty when allowed.
 * Mirrors the host's `is_result_in_use` check so the button explains the block before a click.
 */
export function resultTrashBlockReason(
  result: Pick<ResultSummary, 'job_id' | 'output_path'>,
  media: readonly Pick<MediaItem, 'id' | 'path'>[],
  jobs: readonly Pick<JobRecord, 'id' | 'media_id' | 'status' | 'chained_from'>[],
  activeBatchJobIds: readonly string[] = [],
): string {
  const matchingMediaIds = new Set(
    media
      .filter((item) => outputMatchesInputPath(item.path, result.output_path))
      .map((item) => item.id),
  );
  if (
    activeBatchJobIds.includes(result.job_id) ||
    jobs.some(
      (job) =>
        ACTIVE_JOB_STATUSES.has(job.status) &&
        (job.chained_from === result.job_id || matchingMediaIds.has(job.media_id)),
    )
  ) {
    return TRASH_IN_QUEUE_REASON;
  }
  if (matchingMediaIds.size > 0) {
    return TRASH_IN_INPUTS_REASON;
  }
  return '';
}

export function trashErrorMessage(
  err: Pick<TrashErrorState, 'name' | 'kind'>,
  trash: string,
): string {
  if (err.kind === 'no_trash') {
    return `${err.name} was left where it is: this folder has no ${trash}.`;
  }
  if (err.kind === 'in_use') {
    return `${err.name} is open in another app. Close it there and try again.`;
  }
  return `LocalSR could not move ${err.name} to the ${trash}.`;
}

export function trashMoveOneStatus(name: string, trash: string): string {
  return `Moved ${name} to the ${trash}.`;
}

export function trashMoveAllStatus(moved: number, stayed: number, trash: string): string {
  if (stayed > 0) {
    return `Moved ${moved} of ${moved + stayed} to the ${trash}. ${stayed} could not be moved and are still listed.`;
  }
  if (moved > 0) {
    return `Moved ${moved} ${moved === 1 ? 'output' : 'outputs'} to the ${trash}.`;
  }
  return '';
}

export function trashMoveAllDialogTitle(count: number, trash: string): string {
  return count === 1
    ? `Move this output to the ${trash}?`
    : `Move all ${count} outputs to the ${trash}?`;
}

export function trashMoveAllDialogBody(trash: string): string {
  return `The files leave their folders. You can put them back from the ${trash}. Originals are not touched.`;
}

/** ⌘⌫ on macOS, Delete on Windows and Linux. */
export function isTrashShortcut(
  event: Pick<KeyboardEvent, 'key' | 'metaKey' | 'ctrlKey' | 'altKey'>,
  platform: FfmpegPlatform,
): boolean {
  if (event.ctrlKey || event.altKey) return false;
  if (platform === 'macos') {
    return event.metaKey && event.key === 'Backspace';
  }
  return !event.metaKey && event.key === 'Delete';
}
