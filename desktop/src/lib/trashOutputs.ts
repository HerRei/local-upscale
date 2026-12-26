import { formatNumber, translate, type Translator } from './i18n';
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
  tr: Translator = translate,
): string {
  return (
    result.output_name ||
    result.output_path.split(/[\\/]/).pop() ||
    result.model_label ||
    tr('outputs.trash.fallbackFile')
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
  tr: Translator = translate,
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
    return tr('outputs.trash.inQueueReason');
  }
  if (matchingMediaIds.size > 0) {
    return tr('outputs.trash.inInputsReason');
  }
  return '';
}

export function trashErrorMessage(
  err: Pick<TrashErrorState, 'name' | 'kind'>,
  trash: string,
  tr: Translator = translate,
): string {
  if (err.kind === 'no_trash') {
    return tr('outputs.trash.noTrashError', { name: err.name, trash });
  }
  if (err.kind === 'in_use') {
    return tr('outputs.trash.inUseError', { name: err.name });
  }
  return tr('outputs.trash.genericError', { name: err.name, trash });
}

export function trashMoveOneStatus(
  name: string,
  trash: string,
  tr: Translator = translate,
): string {
  return tr('outputs.trash.movedOne', { name, trash });
}

export function trashDeleteOneStatus(name: string, tr: Translator = translate): string {
  return tr('outputs.trash.deletedOne', { name });
}

export function trashMoveAllStatus(
  moved: number,
  stayed: number,
  trash: string,
  tr: Translator = translate,
  deleted = 0,
): string {
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  if (moved > 0 && deleted > 0) {
    if (stayed > 0) {
      return tr('outputs.trash.movedAndDeletedPartial', {
        moved: fmtInt(moved),
        deleted: fmtInt(deleted),
        stayed: fmtInt(stayed),
        trash,
      });
    }
    return tr('outputs.trash.movedAndDeletedAll', {
      moved: fmtInt(moved),
      deleted: fmtInt(deleted),
      trash,
    });
  }
  if (deleted > 0) {
    if (stayed > 0) {
      return tr('outputs.trash.deletedPartial', {
        deleted: fmtInt(deleted),
        total: fmtInt(deleted + stayed),
        stayed: fmtInt(stayed),
      });
    }
    return tr('outputs.trash.deletedAll', {
      count: deleted,
      formatted: fmtInt(deleted),
    });
  }
  if (stayed > 0) {
    return tr('outputs.trash.movedPartial', {
      moved: fmtInt(moved),
      total: fmtInt(moved + stayed),
      stayed: fmtInt(stayed),
      trash,
    });
  }
  if (moved > 0) {
    return tr('outputs.trash.movedAll', {
      count: moved,
      formatted: fmtInt(moved),
      trash,
    });
  }
  return '';
}

export function trashMoveOneDialogTitle(
  name: string,
  trash: string,
  tr: Translator = translate,
): string {
  return tr('outputs.trash.confirmTitleNamed', { name, trash });
}

export function trashMoveAllDialogTitle(
  count: number,
  trash: string,
  tr: Translator = translate,
): string {
  return tr('outputs.trash.confirmTitle', {
    count,
    formatted: formatNumber(count, { useGrouping: false }),
    trash,
  });
}

/** The dialog body; `count` is 1 for a single output, so the body speaks of one file. */
export function trashMoveAllDialogBody(
  trash: string,
  tr: Translator = translate,
  count = 2,
): string {
  return tr('outputs.trash.confirmBody', { trash, count });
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
