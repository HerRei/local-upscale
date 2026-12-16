import type { ComparePick, MediaItem, MediaResults, ResultSummary } from './types';
import { formatDuration } from './format';
import { formatDate } from './i18n/format';
import { optionLabel, type HardwareGroup } from './hardwareRoutes';
import { NEURAL_ENGINE_ID } from './neuralEngine';
import type { UnfinishedMark } from './unfinished';

/** Only facts saved with the job or read from the output itself. */
export function resultDetails(
  result: ResultSummary,
  width = 0,
  height = 0,
  hardware: HardwareGroup[] = [],
): string[] {
  const noFacesFound = Boolean(result.notes && /no faces were found/i.test(result.notes));
  const labels = (result.stages ?? [])
    .map((stage) => {
      const label = stage.model_label;
      if (!label || label === 'Unknown model') return '';
      if (noFacesFound && (stage.kind === 'faces' || stage.kind === 'face_restore'))
        return `${label} (no faces found)`;
      return label;
    })
    .filter(Boolean);
  if (!labels.length && result.model_label && result.model_label !== 'Unknown model')
    labels.push(result.model_label);
  const fixNames: Record<string, string> = {
    noise: 'Noise',
    jpeg: 'JPEG artifacts',
    blur: 'Blur',
    colour: 'Colour',
    faces: 'Faces',
  };
  const fixes = (result.ui?.fixes ?? [])
    .map((fix) => {
      const name = fixNames[fix];
      if (!name) return '';
      return noFacesFound && fix === 'faces' ? `${name} (no faces found)` : name;
    })
    .filter(Boolean);
  const deviceId =
    result.device === 'mps' && result.neural_engine ? NEURAL_ENGINE_ID : (result.device ?? '');
  // The name the Hardware setting shows; an id the engine no longer lists stays as recorded.
  const device =
    optionLabel(hardware, deviceId) || optionLabel(hardware, result.device ?? '') || result.device;
  const date = result.completed_at > 0 ? new Date(result.completed_at) : null;
  return [
    labels.length ? `${labels.length === 1 ? 'Model' : 'Models'}: ${labels.join(' → ')}` : '',
    fixes.length ? `Fixes: ${fixes.join(' → ')}` : '',
    result.scale ? `Scale: ${result.scale}×` : '',
    width > 0 && height > 0 ? `Output: ${width} × ${height}` : '',
    result.elapsed_seconds > 0 ? `Time: ${formatDuration(result.elapsed_seconds)}` : '',
    device ? `Device: ${device}` : '',
    date && !Number.isNaN(date.getTime()) ? `Date: ${formatDate(date)}` : '',
  ].filter(Boolean);
}

/**
 * The facts on as many lines as the details strip has. Models and fixes, which can be
 * long, take a line each; the short facts share what is left, in their order.
 */
export function detailLines(facts: string[], lines = 4): string[][] {
  const long = facts.filter((fact) => /^(Models?|Fixes):/.test(fact)).slice(0, lines - 1);
  const short = facts.filter((fact) => !long.includes(fact));
  const each = Math.max(1, Math.ceil(short.length / Math.max(1, lines - long.length)));
  const packed: string[][] = long.map((fact) => [fact]);
  for (let index = 0; index < short.length; index += each)
    packed.push(short.slice(index, index + each));
  return packed;
}

export interface OutputGroup {
  media: MediaItem;
  original: ComparePick;
  outputs: { pick: ComparePick; result: ResultSummary }[];
}

/** Join the unbounded bulk histories to the current media list for the Outputs tab. */
export function outputGroups(media: MediaItem[], histories: MediaResults[]): OutputGroup[] {
  const byMedia = new Map(histories.map((history) => [history.media_id, history]));
  return media
    .map((item): OutputGroup => ({
      media: item,
      original: { kind: 'original', media_id: item.id },
      outputs: (byMedia.get(item.id)?.results ?? [])
        .filter((result) => result.status === 'completed')
        .map((result) => ({
          pick: { kind: 'output', media_id: item.id, job_id: result.job_id },
          result,
        })),
    }))
    .filter((group) => group.outputs.length > 0);
}

export const MAX_SLOTS = 4;
export function pickKey(pick: ComparePick): string {
  return JSON.stringify(
    pick.kind === 'original' ? [pick.kind, pick.media_id] : [pick.kind, pick.media_id, pick.job_id],
  );
}
/** The first slot fixes the media kind until every slot is unpicked. */
export function pickKindBlock(
  picks: ComparePick[],
  pick: ComparePick,
  media: { id: string; kind: string }[],
): string {
  const kind = media.find((item) => item.id === picks[0]?.media_id)?.kind;
  const next = media.find((item) => item.id === pick.media_id)?.kind;
  return kind && next && kind !== next
    ? `Compare ${kind === 'video' ? 'videos with videos' : 'images with images'}`
    : '';
}
export function toggleSlot(
  picks: ComparePick[],
  pick: ComparePick,
  media?: { id: string; kind: string }[],
): ComparePick[] {
  const key = pickKey(pick);
  if (picks.some((entry) => pickKey(entry) === key))
    return picks.filter((entry) => pickKey(entry) !== key);
  return picks.length < MAX_SLOTS && !(media && pickKindBlock(picks, pick, media))
    ? [...picks, pick]
    : picks;
}
export function swapSlots(picks: ComparePick[], first: number, second: number): ComparePick[] {
  if (first < 0 || second < 0 || first >= picks.length || second >= picks.length) return picks;
  const next = [...picks];
  [next[first], next[second]] = [next[second], next[first]];
  return next;
}
export function sliderBlock(picks: readonly ComparePick[], kind = 'image'): string {
  if (picks.length < 2) return 'Pick two to use the slider';
  if (picks[0].media_id !== picks[1].media_id)
    return `The slider needs two versions of the same ${kind}; boxes can hold different ${kind}s`;
  return '';
}
const BOX_BAR = 26;
const BOX_GAP = 2;
const BOX_PAD = 12;

export function visibleSlots<T extends { key: string }>(
  items: readonly T[],
  hidden: ReadonlySet<string>,
): T[] {
  if (!items.length || !hidden.size) return [...items];
  const shown = items.filter((item) => !hidden.has(item.key));
  return shown.length > 0 ? shown : [...items];
}

export function slotElapsedTime(item: Pick<CompareItem, 'details'>): string {
  for (const fact of item.details ?? []) {
    const match = /^Time:\s*(.+)$/.exec(fact);
    if (match) return match[1].trim();
  }
  return '';
}

export function boxColumns(
  countOrSlots: number | readonly unknown[],
  stageWidth: number,
  stageHeight: number,
  aspect = 1,
): number {
  const count = typeof countOrSlots === 'number' ? countOrSlots : countOrSlots.length;
  if (count <= 1) return 1;
  if (count === 2) {
    const ratio = Number.isFinite(aspect) && aspect > 0 ? aspect : 1;
    const fit = (cols: number) => {
      const rows = Math.ceil(count / cols);
      const w = Math.max(1, (stageWidth - BOX_GAP * (cols - 1)) / cols - BOX_PAD);
      const h = Math.max(1, (stageHeight - BOX_GAP * (rows - 1)) / rows - BOX_BAR - BOX_PAD);
      return Math.min(w / ratio, h);
    };
    return fit(1) >= fit(2) * 1.15 ? 1 : 2;
  }
  return stageWidth / Math.max(1, stageHeight) >= 2.6 ? count : 2;
}
export interface CompareItem {
  key: string;
  media_kind?: string;
  fps?: number;
  has_audio?: boolean;
  framing_rounding?: number;
  pick: ComparePick;
  media_name: string;
  label: string;
  meta: string;
  details?: string[];
  /** A stopped job's kept result: its mark, and what the view needs to show the kept part. */
  unfinished?: UnfinishedMark;
  preview_data_url: string;
  preview_width?: number;
  preview_height?: number;
  region?: import('./compareRegions').RegionResult | null;
  width: number;
  height: number;
  status: 'loading' | 'ready' | 'error' | 'missing';
  error: string;
}
