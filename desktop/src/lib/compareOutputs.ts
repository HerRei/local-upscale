import type { ComparePick, MediaItem, MediaResults, ResultSummary } from './types';
import { formatDuration } from './format';
import { formatNumber, translate, translateTemplate, type Translator } from './i18n';
import { formatDate } from './i18n/format';
import { optionLabel, type HardwareGroup } from './hardwareRoutes';
import { NEURAL_ENGINE_ID } from './neuralEngine';
import { alignedFraming } from './results';
import type { UnfinishedMark } from './unfinished';

function matchesTemplate(fact: string, template: string, placeholder: string): string | null {
  const index = template.indexOf(placeholder);
  if (index < 0) return null;
  const prefix = template.slice(0, index);
  const suffix = template.slice(index + placeholder.length);
  if (!fact.startsWith(prefix) || !fact.endsWith(suffix)) return null;
  if (fact.length < prefix.length + suffix.length) return null;
  return fact.slice(prefix.length, fact.length - suffix.length);
}

/** The preset a result ran with, as the panel names it: `Quick`, `Best`, `Custom`. */
export function resultQualityName(quality: string | undefined, tr: Translator = translate): string {
  if (!quality) return '';
  if (quality === 'quick') return tr('benchmark.role.quick');
  if (quality === 'best') return tr('benchmark.role.best');
  if (quality === 'custom') return tr('outputs.quality.custom');
  return quality.charAt(0).toUpperCase() + quality.slice(1);
}

/** The clean-up fixes a result ran, by name, in their order (`JPEG artifacts`, `Noise`). */
export function resultFixNames(result: ResultSummary, tr: Translator = translate): string[] {
  return (result.ui?.fixes ?? []).map((fix) => fixName(fix, tr)).filter(Boolean);
}

function fixName(fix: string, tr: Translator): string {
  const names: Record<string, string> = {
    noise: tr('benchmark.role.noise'),
    jpeg: tr('modelCatalog.fix.jpeg'),
    blur: tr('benchmark.role.blur'),
    colour: tr('benchmark.role.colour'),
    faces: tr('benchmark.role.faces'),
  };
  return names[fix] ?? '';
}

/** Only facts saved with the job or read from the output itself. */
export function resultDetails(
  result: ResultSummary,
  width = 0,
  height = 0,
  hardware: HardwareGroup[] = [],
  tr: Translator = translate,
): string[] {
  const noFacesFound = Boolean(result.notes && /no faces were found/i.test(result.notes));
  const labels = (result.stages ?? [])
    .map((stage) => {
      const label = stage.model_label;
      if (!label || label === 'Unknown model') return '';
      if (noFacesFound && (stage.kind === 'faces' || stage.kind === 'face_restore'))
        return tr('compare.details.noFacesFound', { label });
      return label;
    })
    .filter(Boolean);
  if (!labels.length && result.model_label && result.model_label !== 'Unknown model')
    labels.push(result.model_label);
  const fixes = (result.ui?.fixes ?? [])
    .map((fix) => {
      const name = fixName(fix, tr);
      if (!name) return '';
      return noFacesFound && fix === 'faces'
        ? tr('compare.details.noFacesFound', { label: name })
        : name;
    })
    .filter(Boolean);
  const deviceId =
    result.device === 'mps' && result.neural_engine ? NEURAL_ENGINE_ID : (result.device ?? '');
  // The name the Hardware setting shows; an id the engine no longer lists stays as recorded.
  const device = result.actual_devices?.length
    ? result.actual_devices
        .map((id) => optionLabel(hardware, id) || (id === 'cpu' ? 'CPU' : id))
        .join(' + ')
    : optionLabel(hardware, deviceId) ||
      optionLabel(hardware, result.device ?? '') ||
      result.device;
  const date = result.completed_at > 0 ? new Date(result.completed_at) : null;
  return [
    labels.length
      ? tr('compare.details.model', { count: labels.length, models: labels.join(' → ') })
      : '',
    fixes.length ? tr('compare.details.fixes', { fixes: fixes.join(' → ') }) : '',
    result.scale
      ? tr('compare.details.scale', {
          scale: formatNumber(result.scale, { useGrouping: false }),
        })
      : '',
    width > 0 && height > 0
      ? tr('compare.details.output', {
          width: formatNumber(width, { useGrouping: false }),
          height: formatNumber(height, { useGrouping: false }),
        })
      : '',
    result.elapsed_seconds > 0
      ? tr('compare.details.time', { duration: formatDuration(result.elapsed_seconds) })
      : '',
    device ? tr('compare.details.device', { device }) : '',
    date && !Number.isNaN(date.getTime())
      ? tr('compare.details.date', { date: formatDate(date) })
      : '',
  ].filter(Boolean);
}

function isLongDetailFact(fact: string): boolean {
  if (/^(Models?|Fixes):/.test(fact)) return true;
  return (
    matchesTemplate(fact, translateTemplate('compare.details.model', 1), '{{models}}') !== null ||
    matchesTemplate(fact, translateTemplate('compare.details.model', 2), '{{models}}') !== null ||
    matchesTemplate(fact, translateTemplate('compare.details.fixes'), '{{fixes}}') !== null
  );
}

/**
 * The facts on as many lines as the details strip has. Models and fixes, which can be
 * long, take a line each; the short facts share what is left, in their order.
 */
export function detailLines(facts: string[], lines = 4): string[][] {
  const long = facts.filter((fact) => isLongDetailFact(fact)).slice(0, lines - 1);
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
  tr: Translator = translate,
): string {
  const kind = media.find((item) => item.id === picks[0]?.media_id)?.kind;
  const next = media.find((item) => item.id === pick.media_id)?.kind;
  if (!kind || !next || kind === next) return '';
  return kind === 'video'
    ? tr('compare.block.videosWithVideos')
    : tr('compare.block.imagesWithImages');
}
export function toggleSlotOutcome(
  picks: ComparePick[],
  pick: ComparePick,
  media?: { id: string; kind: string }[],
  tr: Translator = translate,
): { picks: ComparePick[]; reason: string } {
  const key = pickKey(pick);
  if (picks.some((entry) => pickKey(entry) === key)) {
    return { picks: picks.filter((entry) => pickKey(entry) !== key), reason: '' };
  }
  const kindError = media ? pickKindBlock(picks, pick, media, tr) : '';
  if (kindError) return { picks, reason: kindError };
  if (picks.length >= MAX_SLOTS) {
    return { picks, reason: tr('outputs.maxSlotsTitle') };
  }
  return { picks: [...picks, pick], reason: '' };
}
export function toggleSlot(
  picks: ComparePick[],
  pick: ComparePick,
  media?: { id: string; kind: string }[],
): ComparePick[] {
  return toggleSlotOutcome(picks, pick, media).picks;
}
export function disambiguateCompareLabels<T extends { label: string }>(items: readonly T[]): T[] {
  const counts = new Map<string, number>();
  for (const item of items) counts.set(item.label, (counts.get(item.label) ?? 0) + 1);
  const seen = new Map<string, number>();
  return items.map((item) => {
    if ((counts.get(item.label) ?? 0) <= 1) return item;
    const next = (seen.get(item.label) ?? 0) + 1;
    seen.set(item.label, next);
    return { ...item, label: `${item.label} #${next}` };
  });
}
export function swapSlots(picks: ComparePick[], first: number, second: number): ComparePick[] {
  if (first < 0 || second < 0 || first >= picks.length || second >= picks.length) return picks;
  const next = [...picks];
  [next[first], next[second]] = [next[second], next[first]];
  return next;
}
export function sliderBlock(
  picks: readonly ComparePick[],
  kind = 'image',
  tr: Translator = translate,
  items?: readonly Pick<CompareItem, 'width' | 'height' | 'status' | 'framing_rounding'>[],
): string {
  if (picks.length < 2) return tr('compare.block.pickTwo');
  if (picks[0].media_id !== picks[1].media_id) {
    return kind === 'video' ? tr('compare.block.sameVideo') : tr('compare.block.sameImage');
  }
  if (items && items.length >= 2) {
    const [first, second] = items;
    if (
      first.status === 'ready' &&
      second.status === 'ready' &&
      first.width > 0 &&
      first.height > 0 &&
      second.width > 0 &&
      second.height > 0 &&
      !alignedFraming(
        first,
        second,
        Math.max(first.framing_rounding ?? 1, second.framing_rounding ?? 1),
      )
    ) {
      return tr('compare.block.differentFraming');
    }
  }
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
  const localizedTemplate = translateTemplate('compare.details.time');
  for (const fact of item.details ?? []) {
    const match = /^Time:\s*(.+)$/.exec(fact);
    if (match) return match[1].trim();
    const localized = matchesTemplate(fact, localizedTemplate, '{{duration}}');
    if (localized !== null && localized.trim()) return localized.trim();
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
export interface CompareViewState {
  zoom: number;
  panX: number;
  panY: number;
  compare: number;
  hiddenKeys: string[];
  desiredTime: number;
  playbackRate: number;
  audioChoice: string;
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
