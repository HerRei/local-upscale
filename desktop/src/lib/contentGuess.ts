import { available } from './comingSoon';
import { translate, type MessageKey, type Translator } from './i18n';
import { isFitsMedia } from './outputFormats';
import type { AutopilotPlan, CatalogModel, MediaItem, MediaKind, UiSettings } from './types';

export type AutoContentKind = 'photo' | 'illustration' | 'film' | 'old_video' | 'astro';

export interface ContentGuess {
  content: AutoContentKind;
  confidence: 'high' | 'medium' | 'default';
  /** Why, as a key: the app stores it and translates it when shown, so it follows a language switch. */
  reasonKey: MessageKey | '';
  reason: string;
}

function guess(
  content: AutoContentKind,
  confidence: ContentGuess['confidence'],
  reasonKey: MessageKey,
  tr: Translator,
): ContentGuess {
  return { content, confidence, reasonKey, reason: tr(reasonKey) };
}

const OLD_VIDEO_NAME_RE =
  /(?:^|[\s._\-/\\()])(vhs|s-?vhs|hi8|video8|minidv|betamax|camcorder|ntsc|pal|dvd|vob|interlaced|deinterlace|tv[-_ ]?rip|crt|composite|tape|dv[-_ ]?capture)(?:$|[\s._\-/\\()])/i;

const FILM_NAME_RE =
  /(?:^|[\s._\-/\\()])(8mm|super[-_ ]?8|16mm|35mm|65mm|70mm|kodak|portra|ultramax|ektar|tri[-_ ]?x|ilford|hp5|fp4|cinestill|fuji(?:color|film|chrome)?|velvia|provia|agfa|negative|film[-_ ]?scan|film[-_ ]?grain|celluloid|reel|telecine)(?:$|[\s._\-/\\()])/i;

const ILLUSTRATION_NAME_RE =
  /(?:^|[\s._\-/\\()])(anime|manga|cartoon|comic|cel|sprite|pixel[-_ ]?art|line[-_ ]?art|sketch|drawing|illustrat(?:ion|ed)|artwork|fan[-_ ]?art|chibi|toon|vector|clipart|concept[-_ ]?art|watercolor|gouache|storyboard|animation|animatic)(?:$|[\s._\-/\\()])/i;

const SD_BROADCAST_SIZES = new Set([
  '720x480',
  '720x576',
  '704x480',
  '704x576',
  '640x480',
  '768x576',
  '480x360',
  '352x240',
  '352x288',
  '320x240',
]);

function nameAndParent(media: Pick<MediaItem, 'name' | 'path'>): string {
  const parts = (media.path || '').split(/[\\/]/).filter(Boolean);
  const parent = parts.length >= 2 ? parts[parts.length - 2] : '';
  return parent ? `${parent} ${media.name}` : media.name;
}

/** True when the catalog has at least one available (non-stand-in) model for Astro content. */
export function hasAvailableAstroModel(
  models: readonly Pick<CatalogModel, 'content' | 'availability'>[] | undefined,
): boolean {
  return available(models ?? []).some((model) => model.content?.includes('astro'));
}

/** True when the catalog lists any model (available or stand-in) for Astro content. */
export function hasAnyAstroModel(
  models: readonly Pick<CatalogModel, 'content'>[] | undefined,
): boolean {
  return (models ?? []).some((model) => model.content?.includes('astro'));
}

/**
 * Synchronous, zero-cost Content guess from file metadata, video scan flags,
 * standard-definition broadcast dimensions, and filename/folder cues.
 */
export function guessContentFromMetadata(
  media:
    | (Pick<MediaItem, 'name' | 'path' | 'kind' | 'width' | 'height' | 'fps' | 'field_order'> &
        Partial<Pick<MediaItem, 'source_format'>>)
    | undefined,
  options?: {
    models?: readonly Pick<CatalogModel, 'content' | 'availability'>[];
    astroAvailable?: boolean;
  },
  tr: Translator = translate,
): ContentGuess {
  if (!media) return { content: 'photo', confidence: 'default', reasonKey: '', reason: '' };

  if (media.kind === 'image' && isFitsMedia(media)) {
    const astroOk =
      options?.astroAvailable !== undefined
        ? options.astroAvailable
        : hasAvailableAstroModel(options?.models);
    return astroOk
      ? guess('astro', 'high', 'contentGuess.fitsAstro', tr)
      : guess('photo', 'high', 'contentGuess.fitsFile', tr);
  }

  if (media.kind === 'video' && (media.field_order === 'tff' || media.field_order === 'bff')) {
    return guess('old_video', 'high', 'contentGuess.interlacedVideo', tr);
  }

  const label = nameAndParent(media);

  if (ILLUSTRATION_NAME_RE.test(label)) {
    return guess('illustration', 'high', 'contentGuess.artworkName', tr);
  }
  if (OLD_VIDEO_NAME_RE.test(label)) {
    return guess('old_video', 'high', 'contentGuess.analogName', tr);
  }
  if (FILM_NAME_RE.test(label)) {
    return guess('film', 'high', 'contentGuess.filmName', tr);
  }

  if (media.kind === 'video') {
    if (media.fps >= 15.5 && media.fps <= 18.5) {
      return guess('film', 'medium', 'contentGuess.classicFilmFps', tr);
    }
    if (media.width > 0 && media.height > 0) {
      const dims = `${media.width}x${media.height}`;
      if (SD_BROADCAST_SIZES.has(dims)) {
        return guess('old_video', 'medium', 'contentGuess.sdVideo', tr);
      }
    }
  }

  return guess('photo', 'default', 'contentGuess.defaultCamera', tr);
}

/**
 * Fast pixel-level Content heuristic over a downsampled RGBA thumbnail (typically 64×64).
 * Deliberately conservative so normal camera photos stay `photo`, while flat-shaded
 * illustrations/anime/screenshots with crisp edges classify as `illustration` and
 * grainy monochrome/sepia scans classify as `film`.
 */
export function guessContentFromPixels(
  rgba: Uint8ClampedArray,
  width: number,
  height: number,
  _mediaKind: MediaKind = 'image',
  tr: Translator = translate,
): ContentGuess | null {
  if (width < 8 || height < 8 || rgba.length < width * height * 4) return null;

  const totalPixels = width * height;
  const binCounts = new Uint32Array(4096); // 4-bit per channel (16×16×16)
  let flatPairs = 0;
  let strongEdgePairs = 0;
  let totalPairs = 0;

  let satSum = 0;
  let midtoneLapSum = 0;
  let midtoneCount = 0;
  let shadowLapSum = 0;
  let shadowCount = 0;

  const luma = new Float32Array(totalPixels);

  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      const idx = y * width + x;
      const p = idx * 4;
      const r = rgba[p];
      const g = rgba[p + 1];
      const b = rgba[p + 2];

      const bin = ((r >> 4) << 8) | ((g >> 4) << 4) | (b >> 4);
      binCounts[bin] += 1;

      const maxC = r > g ? (r > b ? r : b) : g > b ? g : b;
      const minC = r < g ? (r < b ? r : b) : g < b ? g : b;
      satSum += maxC > 0 ? (maxC - minC) / maxC : 0;
      luma[idx] = 0.299 * r + 0.587 * g + 0.114 * b;

      if (x + 1 < width) {
        const q = (idx + 1) * 4;
        const d = Math.max(
          Math.abs(r - rgba[q]),
          Math.abs(g - rgba[q + 1]),
          Math.abs(b - rgba[q + 2]),
        );
        if (d <= 4) flatPairs += 1;
        if (d >= 28) strongEdgePairs += 1;
        totalPairs += 1;
      }
      if (y + 1 < height) {
        const q = (idx + width) * 4;
        const d = Math.max(
          Math.abs(r - rgba[q]),
          Math.abs(g - rgba[q + 1]),
          Math.abs(b - rgba[q + 2]),
        );
        if (d <= 4) flatPairs += 1;
        if (d >= 28) strongEdgePairs += 1;
        totalPairs += 1;
      }
    }
  }

  for (let y = 1; y < height - 1; y++) {
    for (let x = 1; x < width - 1; x++) {
      const idx = y * width + x;
      const c = luma[idx];
      const lap = Math.abs(
        4 * c - luma[idx - 1] - luma[idx + 1] - luma[idx - width] - luma[idx + width],
      );
      if (c >= 55 && c <= 200) {
        midtoneLapSum += lap;
        midtoneCount += 1;
      } else if (c < 55) {
        shadowLapSum += lap;
        shadowCount += 1;
      }
    }
  }

  let uniqueBins = 0;
  const topBins: number[] = [];
  for (let i = 0; i < 4096; i++) {
    const count = binCounts[i];
    if (count > 0) {
      uniqueBins += 1;
      if (topBins.length < 8) {
        topBins.push(count);
        topBins.sort((a, b) => b - a);
      } else if (count > topBins[7]) {
        topBins[7] = count;
        topBins.sort((a, b) => b - a);
      }
    }
  }
  const top8Sum = topBins.reduce((sum, count) => sum + count, 0);
  const top8Coverage = top8Sum / totalPixels;
  const flatRatio = totalPairs > 0 ? flatPairs / totalPairs : 0;
  const edgeRatio = totalPairs > 0 ? strongEdgePairs / totalPairs : 0;
  const meanSat = satSum / totalPixels;

  // Flat-shaded artwork, anime, cartoons, comics: high flat fills + clean ink/color boundaries.
  if (
    (flatRatio >= 0.62 && edgeRatio >= 0.05 && top8Coverage >= 0.52) ||
    (flatRatio >= 0.72 && edgeRatio >= 0.035 && uniqueBins <= 64)
  ) {
    return guess('illustration', 'medium', 'contentGuess.flatRegions', tr);
  }

  // Monochrome/sepia film scans with fine midtone-peaked grain texture.
  const midtoneLap = midtoneCount > 0 ? midtoneLapSum / midtoneCount : 0;
  const shadowLap = shadowCount > 0 ? shadowLapSum / shadowCount : 0;
  if (
    meanSat < 0.08 &&
    midtoneCount >= totalPixels * 0.25 &&
    midtoneLap >= 9.0 &&
    (shadowCount < 16 || midtoneLap >= shadowLap * 1.1) &&
    flatRatio < 0.35
  ) {
    return guess('film', 'medium', 'contentGuess.monoGrain', tr);
  }

  return null;
}

/**
 * Analyze an already-loaded preview data URL in the browser using an offscreen
 * 64×64 canvas. Safe no-op in SSR/jsdom/headless environments without canvas 2D.
 */
export async function guessContentFromPreviewUrl(
  previewUrl: string,
  mediaKind: MediaKind = 'image',
): Promise<ContentGuess | null> {
  if (!previewUrl || typeof document === 'undefined' || typeof Image === 'undefined') {
    return null;
  }
  return new Promise((resolve) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => {
      try {
        const w = Math.max(8, Math.min(64, img.naturalWidth || 64));
        const h = Math.max(8, Math.min(64, img.naturalHeight || 64));
        const canvas = document.createElement('canvas');
        canvas.width = w;
        canvas.height = h;
        const ctx = canvas.getContext('2d', { willReadFrequently: true });
        if (!ctx) {
          resolve(null);
          return;
        }
        ctx.drawImage(img, 0, 0, w, h);
        const data = ctx.getImageData(0, 0, w, h).data;
        resolve(guessContentFromPixels(data, w, h, mediaKind));
      } catch {
        resolve(null);
      }
    };
    img.onerror = () => resolve(null);
    img.src = previewUrl;
  });
}

const VALID_CONTENTS = new Set<AutoContentKind>([
  'photo',
  'illustration',
  'film',
  'old_video',
  'astro',
]);
const VALID_MANUAL_CONTENTS = new Set<UiSettings['content']>([
  'photo',
  'illustration',
  'film',
  'old_video',
  'astro',
  'scan',
]);

export const MANUAL_CONTENT_STORAGE_KEY = 'localsr.manualContentByMedia.v1';
const MAX_SAVED_MANUAL_CONTENT = 200;
/** The entry for a Content pick made while the settings applied to all files. */
export const SHARED_MANUAL_CONTENT_KEY = '*shared';

/**
 * Whether Content for ``media`` was picked by hand. A file without its own settings uses
 * the shared ones, so a pick made for all files counts for it too: selecting another
 * file must not run auto-detect over that choice (GUI test R2 B2-01).
 */
export function contentIsManual(
  manual: ReadonlyMap<string, UiSettings['content']>,
  media: Pick<MediaItem, 'id' | 'own_settings'> | null | undefined,
): boolean {
  if (!media) return false;
  if (manual.has(media.id)) return true;
  return !media.own_settings && manual.has(SHARED_MANUAL_CONTENT_KEY);
}

/** Load per-media manual Content choices remembered across restarts. */
export function loadManualContent(): Map<string, UiSettings['content']> {
  const result = new Map<string, UiSettings['content']>();
  try {
    const raw =
      typeof window !== 'undefined'
        ? window.localStorage?.getItem(MANUAL_CONTENT_STORAGE_KEY)
        : null;
    if (!raw) return result;
    const parsed = JSON.parse(raw) as unknown;
    if (!parsed || typeof parsed !== 'object' || Array.isArray(parsed)) return result;
    for (const [id, content] of Object.entries(parsed as Record<string, unknown>)) {
      if (
        id &&
        typeof content === 'string' &&
        VALID_MANUAL_CONTENTS.has(content as UiSettings['content'])
      ) {
        result.set(id, content as UiSettings['content']);
      }
    }
  } catch {
    // Ignore storage unavailability or malformed JSON.
  }
  return result;
}

/** Save per-media manual Content choices so restarts keep what the user picked. */
export function saveManualContent(entries: ReadonlyMap<string, UiSettings['content']>): void {
  try {
    if (typeof window === 'undefined' || !window.localStorage) return;
    const pairs = [...entries.entries()].slice(-MAX_SAVED_MANUAL_CONTENT);
    window.localStorage.setItem(
      MANUAL_CONTENT_STORAGE_KEY,
      JSON.stringify(Object.fromEntries(pairs)),
    );
  } catch {
    // Ignore storage quota or private-mode failures.
  }
}

/** Extract a confirmed Content domain from an Autopilot diagnosis plan when available. */
export function contentFromAutopilot(
  plan: AutopilotPlan | null | undefined,
  mediaId: string | undefined,
): AutoContentKind | null {
  if (!plan || !mediaId || plan.media_id !== mediaId) return null;
  const fromChange = plan.change?.content as AutoContentKind | undefined;
  if (fromChange && VALID_CONTENTS.has(fromChange)) return fromChange;
  const contentFinding = plan.findings?.find((finding) => finding.defect === 'content');
  const fromEvidence = contentFinding?.evidence?.kind;
  if (typeof fromEvidence === 'string' && VALID_CONTENTS.has(fromEvidence as AutoContentKind)) {
    return fromEvidence as AutoContentKind;
  }
  return null;
}
