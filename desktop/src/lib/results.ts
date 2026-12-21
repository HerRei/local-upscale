import { backendDetail, backendStageName } from './backendText';
/**
 * Saved results of one image and the pair the preview compares.
 *
 * Nothing here knows the layout: a split, two panes or a flip view take the
 * same choice, labels and side states. The host owns the history and checks
 * every target before it decodes anything (`list_media_results`,
 * `request_image_comparison`).
 */
import { formatNumber, translate, type Translator } from './i18n';
import { unfinishedMark, type PaneUnfinished } from './unfinished';
import type { RegionResult } from './compareRegions';
import type {
  ComparisonPair,
  ComparisonSlot,
  FixKind,
  MediaResults,
  PairChoice,
  ResultSummary,
  ResultTarget,
} from './types';

export const ORIGINAL = 'original';
type Side = 'showing' | 'against';
type Size = { width?: number; height?: number };

/** Completed results whose file exists: what Showing and against can hold. */
export function selectableResults(results: ResultSummary[]): ResultSummary[] {
  return results.filter((result) => result.status === 'completed' && result.available);
}

/** Unpinned, Showing follows the newest saved result against the Original. */
export function defaultChoice(history: MediaResults | undefined): PairChoice {
  return { showing: history?.default_result_id ?? ORIGINAL, against: ORIGINAL, pinned: false };
}

/** A manual choice holds until one of its results is no longer available. */
export function effectiveChoice(
  history: MediaResults | undefined,
  saved: PairChoice | undefined,
): PairChoice {
  if (!saved?.pinned || !history) return defaultChoice(history);
  const gone = (target: ResultTarget) =>
    target !== ORIGINAL &&
    history.results.some((result) => result.job_id === target && !result.available);
  return gone(saved.showing) || gone(saved.against) ? defaultChoice(history) : saved;
}

/** Choose one side; choosing what the other side holds swaps the two. */
export function chooseTarget(choice: PairChoice, side: Side, target: ResultTarget): PairChoice {
  const other: Side = side === 'showing' ? 'against' : 'showing';
  const next = { ...choice, pinned: true };
  if (choice[other] === target) next[other] = choice[side];
  next[side] = target;
  return next;
}

/**
 * Previous Result (older) and Next Result (newer) move Showing only: they skip
 * results without a file and the one the reference side holds, and stop at
 * the ends (null). From the Original, Previous goes to the newest result.
 */
export function stepShowing(
  results: ResultSummary[],
  choice: PairChoice,
  direction: 'older' | 'newer',
): ResultTarget | null {
  const usable = selectableResults(results).filter(
    (result) => result.job_id === choice.showing || result.job_id !== choice.against,
  );
  const index = usable.findIndex((result) => result.job_id === choice.showing);
  if (index < 0) return direction === 'older' ? (usable[0]?.job_id ?? null) : null;
  return usable[index + (direction === 'older' ? 1 : -1)]?.job_id ?? null;
}

/** A pair slot belongs to the current choice only if media and target match. */
export function slotFor(
  pair: ComparisonPair | undefined,
  mediaId: string,
  side: Side,
  target: ResultTarget,
): ComparisonSlot | undefined {
  return pair?.media_id === mediaId && pair[side].target_id === target ? pair[side] : undefined;
}

/**
 * Rounding, in pixels of the saved file, that a result's size may differ from
 * its source's shape by. An upscale is off by a pixel at most; an edit is sized
 * by `edit_dimensions` (image_edit.py), which rounds each side down to a
 * multiple of 32 after fitting the long edge to the chosen Edit size.
 */
export function framingRounding(result: ResultSummary | undefined): number {
  return result?.kind === 'edit' ? 32 : 1;
}

/**
 * Same framing as the source (within `rounding` pixels per side of the saved
 * size), so it can share a split. A side that lost less than `rounding` pixels
 * moves the cross product of the two shapes by less than `rounding` times the
 * source's long edge.
 */
export function alignedFraming(output: Size, source: Size, rounding = 1): boolean {
  if (!output.width || !output.height || !source.width || !source.height) return true;
  return (
    Math.abs(output.width * source.height - output.height * source.width) <=
    rounding * Math.max(source.width, source.height)
  );
}

function times(value: number): string {
  return formatNumber(Number(value.toFixed(value < 10 ? 2 : 1)), {
    useGrouping: false,
    maximumFractionDigits: 2,
  });
}

/**
 * How large the saved file is against the source ("4× output"), from the
 * decoded output dimensions when they are known, else from the recorded
 * scale. Both sides are bounded previews, so neither is called enlarged. An
 * Edit is not an enlargement, so it gives the size of its file.
 */
export function scaleLabel(
  result: ResultSummary,
  output: Size = {},
  source: Size = {},
  tr: Translator = translate,
): string {
  if (result.kind === 'edit')
    return output.width && output.height
      ? `${output.width} × ${output.height}`
      : tr('statusBar.action.edit');
  if (output.width && source.width)
    return tr('viewer.results.scaleOutput', { scale: times(output.width / source.width) });
  return result.scale > 0
    ? tr('viewer.results.scaleOutput', {
        scale: formatNumber(result.scale, { useGrouping: false }),
      })
    : '';
}

/** A divider or chip label: the model and its output scale, or Original. */
export function sideLabel(
  result: ResultSummary | undefined,
  output: Size = {},
  source: Size = {},
  tr: Translator = translate,
): string {
  if (!result) return tr('modelExample.original');
  return [result.model_label, scaleLabel(result, output, source, tr)].filter(Boolean).join(' · ');
}

export const paneMark = (
  row: ResultSummary | undefined,
  about: Parameters<typeof unfinishedMark>[1],
): PaneUnfinished | null => {
  const mark = unfinishedMark(row, about);
  return row && mark ? { id: row.job_id, ...mark } : null;
};

/** What a layout draws for one side of the comparison. */
export interface ComparisonSide {
  /** The bounded preview; '' while it loads or after it failed. */
  src: string;
  label: string;
  state: 'ready' | 'loading' | 'error';
  error: string;
  width?: number;
  height?: number;
  previewWidth?: number;
  previewHeight?: number;
  region?: RegionResult | null;
}

export interface SideView extends ComparisonSide {
  /** The saved file's dimensions once decoded (the source's for the Original). */
  width: number;
  height: number;
  previewWidth: number;
  previewHeight: number;
  region: RegionResult | null;
}

/**
 * One side of the chosen pair. The Original is the probe thumbnail, never a
 * decoded result. A result is ready once its pair slot holds its preview;
 * `automatic` is the completion preview of the job that just finished, used
 * while the slot is still decoding the same file.
 */
export function describeSide(
  target: ResultTarget,
  result: ResultSummary | undefined,
  slot: ComparisonSlot | undefined,
  source: { width: number; height: number; preview_data_url: string },
  automatic = '',
  tr: Translator = translate,
): SideView {
  if (target === ORIGINAL)
    return {
      src: source.preview_data_url,
      label: tr('modelExample.original'),
      state: 'ready',
      error: '',
      width: source.width,
      height: source.height,
      previewWidth: 0,
      previewHeight: 0,
      region: null,
    };
  const output = {
    width: slot?.width ?? 0,
    height: slot?.height ?? 0,
    previewWidth: slot?.preview_width ?? 0,
    previewHeight: slot?.preview_height ?? 0,
    region: slot?.region ?? null,
  };
  const label = result ? sideLabel(result, output, source, tr) : tr('viewer.results.savedResult');
  if (slot?.preview_data_url)
    return { src: slot.preview_data_url, label, state: 'ready', error: '', ...output };
  if (slot?.error) return { src: '', label, state: 'error', error: slot.error, ...output };
  if (automatic)
    return {
      src: automatic,
      label,
      state: 'ready',
      error: '',
      width: 0,
      height: 0,
      previewWidth: 0,
      previewHeight: 0,
      region: null,
    };
  return {
    src: '',
    label,
    state: 'loading',
    error: '',
    width: 0,
    height: 0,
    previewWidth: 0,
    previewHeight: 0,
    region: null,
  };
}

/** `Skipped: {Fix}, {reason}` lines for fixes skipped during a finished job (W-12, L169). */
export function skippedFixLines(
  result: Pick<ResultSummary, 'skipped' | 'ui'> | null | undefined,
  tr: Translator = translate,
): string[] {
  const skipped = result?.skipped?.length ? result.skipped : (result?.ui?.skipped ?? []);
  return skipped
    .filter((entry) => entry.step.trim().length > 0)
    .map((entry) => {
      const step = backendStageName(entry.step.trim(), tr);
      const reason = backendDetail(entry.reason.trim(), tr);
      return reason
        ? tr('viewer.results.skippedFixWithReason', { step, reason })
        : tr('viewer.results.skippedFix', { step });
    });
}
