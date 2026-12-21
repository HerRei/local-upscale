import { formatNumber, translate, type Translator } from './i18n';

/**
 * The section of a video that the preview runs: a range of seconds with its limits (one second at
 * least, a minute at most), snapped to frames where the frame rate is known. Pure; the window
 * keeps the range and shows it on the transport.
 */

/** A part of a video in seconds from its start; `end` is the time after its last frame. */
export interface SectionRange {
  start: number;
  end: number;
}

/** The part of the video the section starts with, and its shortest and longest length. */
export const SECTION_OPENING = 5;
export const SECTION_MIN = 1;
export const SECTION_MAX = 60;

const EPSILON = 1e-6;

/** The time of the nearest frame; hundredths of a second where no frame rate is known. */
function nearest(time: number, fps: number): number {
  return fps > 0 ? Math.round(time * fps) / fps : Math.round(time * 100) / 100;
}

function after(time: number, fps: number): number {
  return fps > 0 ? Math.ceil(time * fps - EPSILON) / fps : Math.ceil(time * 100 - EPSILON) / 100;
}

function before(time: number, fps: number): number {
  return fps > 0 ? Math.floor(time * fps + EPSILON) / fps : Math.floor(time * 100 + EPSILON) / 100;
}

function held(value: number, low: number, high: number): number {
  return Math.min(high, Math.max(low, value));
}

/** The shortest length the video allows: a second, or the whole video when it is shorter. */
function shortest(duration: number): number {
  return Math.min(SECTION_MIN, duration);
}

/**
 * Five seconds from the playhead, pulled back so that it ends inside the video. A video shorter
 * than five seconds is one range. Null when the length is not known.
 */
export function openingRange(time: number, duration: number, fps = 0): SectionRange | null {
  if (!(duration > 0)) return null;
  if (duration <= SECTION_OPENING) return { start: 0, end: duration };
  const start = before(held(time, 0, duration - SECTION_OPENING), fps);
  return { start, end: Math.min(duration, nearest(start + SECTION_OPENING, fps)) };
}

/**
 * The start moved to `time`. An end that would then lie less than a second after it moves on,
 * or a start that would leave more than a minute moves the end back; at the end of the video
 * the start is pulled back instead.
 */
export function setIn(range: SectionRange, time: number, duration: number, fps = 0): SectionRange {
  const least = shortest(duration);
  let start = held(nearest(time, fps), 0, duration);
  let end = range.end;
  if (end - start < least - EPSILON) {
    end = after(start + least, fps);
    if (end > duration) {
      end = duration;
      start = Math.max(0, after(duration - least, fps));
    }
  }
  if (end - start > SECTION_MAX + EPSILON) end = before(start + SECTION_MAX, fps);
  return { start, end };
}

/** The end moved to `time`, with the same limits; the start gives way. */
export function setOut(range: SectionRange, time: number, duration: number, fps = 0): SectionRange {
  const least = shortest(duration);
  let end = held(nearest(time, fps), 0, duration);
  let start = range.start;
  if (end - start < least - EPSILON) {
    start = before(end - least, fps);
    if (start < 0) {
      start = 0;
      end = Math.min(duration, after(least, fps));
    }
  }
  if (end - start > SECTION_MAX + EPSILON) start = after(end - SECTION_MAX, fps);
  return { start, end };
}

/** A handle moved by one frame (one hundredth of a second without a frame rate) or one second. */
export function moveHandle(
  range: SectionRange,
  handle: 'start' | 'end',
  direction: -1 | 1,
  by: 'frame' | 'second',
  duration: number,
  fps = 0,
): SectionRange {
  const amount = by === 'second' ? 1 : fps > 0 ? 1 / fps : 0.01;
  return handle === 'start'
    ? setIn(range, range.start + direction * amount, duration, fps)
    : setOut(range, range.end + direction * amount, duration, fps);
}

/** The frames the host runs: the start frame, and the end frame after the last one. */
export interface FrameRange {
  start_frame: number;
  end_frame: number;
}

/**
 * `start_frame = round(start × fps)`, `end_frame = round(end × fps)` (exclusive), with the end
 * held to the frames the file has and after the start. Null without a frame rate.
 */
export function frameRange(range: SectionRange, fps: number, frameCount = 0): FrameRange | null {
  if (!(fps > 0)) return null;
  const last = frameCount > 0 ? frameCount : Number.POSITIVE_INFINITY;
  const start = Math.min(Math.round(range.start * fps), Math.max(0, last - 1));
  const end = Math.min(Math.max(Math.round(range.end * fps), start + 1), last);
  return { start_frame: start, end_frame: end };
}

/** Effective frame rate for a video or image sequence (honouring Source rate override). */
export function sequenceFps(media: { fps: number; sequence_fps?: number | null }): number {
  return media.sequence_fps && media.sequence_fps > 0 ? media.sequence_fps : media.fps;
}

/** Map a timeline section range on an image sequence to source frame numbers via Source rate. */
export function sequenceFrameRange(
  range: SectionRange,
  media: { fps: number; sequence_fps?: number | null; frame_count: number },
): FrameRange | null {
  return frameRange(range, sequenceFps(media), media.frame_count);
}

/** True when a section failure message only reports a user cancellation (W-22 #3). */
export function isCancelledSectionError(error: string): boolean {
  return /^\s*cancell?ed\b/i.test(error);
}

/** `0:12.4`, or `1:02:03.4` past an hour: a clock with tenths. */
export function sectionTime(seconds: number): string {
  const tenths = Math.round(Math.max(0, seconds) * 10);
  const whole = Math.floor(tenths / 10);
  const hours = Math.floor(whole / 3600);
  const minutes = Math.floor((whole % 3600) / 60);
  const rest = String(whole % 60).padStart(2, '0');
  const fraction = tenths % 10;
  return hours > 0
    ? `${hours}:${String(minutes).padStart(2, '0')}:${rest}.${fraction}`
    : `${minutes}:${rest}.${fraction}`;
}

/** `Section 0:12.4 – 0:17.4 · 5.0 s` */
export function sectionLabel(range: SectionRange, tr: Translator = translate): string {
  const duration = formatNumber(Math.max(0, range.end - range.start), {
    minimumFractionDigits: 1,
    maximumFractionDigits: 1,
    useGrouping: false,
  });
  return tr('viewer.section.label', {
    start: sectionTime(range.start),
    end: sectionTime(range.end),
    duration,
  });
}

/** The time of the whole job times the section's share of the video; null without an estimate. */
export function sectionEstimate(
  whole: number | null | undefined,
  range: SectionRange,
  duration: number,
): number | null {
  if (!whole || !(whole > 0) || !(duration > 0)) return null;
  return whole * (Math.max(0, range.end - range.start) / duration);
}

export function sameRange(a: SectionRange | null, b: SectionRange | null): boolean {
  return a === b || (a !== null && b !== null && a.start === b.start && a.end === b.end);
}

/** What the bar of the section preview says between the range and the help. */
export type SectionPhase =
  /** Nothing run yet: `seconds` is the estimate for this part, or null. */
  | { kind: 'ready'; seconds: number | null; download?: string; downloadNeeded?: boolean }
  | { kind: 'running'; frame: number; frames: number; seconds: number | null }
  /** A clip is on show; `stale` when the plan or the range changed after it was made. */
  | {
      kind: 'done';
      stale: boolean;
      seconds: number | null;
      download?: string;
      downloadNeeded?: boolean;
    }
  | { kind: 'failed'; error: string; download?: string; downloadNeeded?: boolean }
  /** The panel's own line: there is nothing to run. */
  | { kind: 'empty'; reason: string };

export interface SectionPhaseInput {
  /** The panel's reason when nothing is ticked; empty when there is work. */
  emptyReason: string;
  running: boolean;
  frame: number;
  frames: number;
  /** The engine's time left for the running job, or null. */
  secondsLeft: number | null;
  failure: string;
  clip: boolean;
  stale: boolean;
  estimate: number | null;
  /** The size of the models still to download, as text, when the run has to fetch them first. */
  download?: string;
  /** True when missing models must be downloaded even if their combined size is unknown. */
  downloadNeeded?: boolean;
}

/** The state of the bar: a run that goes on, nothing to run, a failure, a clip, or ready. */
export function sectionPhase(input: SectionPhaseInput): SectionPhase {
  if (input.running) {
    return {
      kind: 'running',
      frame: Math.max(0, Math.floor(input.frame)),
      frames: Math.max(0, Math.floor(input.frames)),
      seconds: input.secondsLeft !== null && input.secondsLeft > 0 ? input.secondsLeft : null,
    };
  }
  if (input.emptyReason) return { kind: 'empty', reason: input.emptyReason };
  const dlFields = input.download
    ? { download: input.download, ...(input.downloadNeeded ? { downloadNeeded: true } : {}) }
    : input.downloadNeeded
      ? { downloadNeeded: true }
      : {};
  if (input.failure && !isCancelledSectionError(input.failure))
    return { kind: 'failed', error: input.failure, ...dlFields };
  if (input.clip) {
    return {
      kind: 'done',
      stale: input.stale,
      seconds: input.estimate,
      ...(input.stale ? dlFields : {}),
    };
  }
  return { kind: 'ready', seconds: input.estimate, ...dlFields };
}

/**
 * A video's results without the clips of its section previews, which stay out of every normal
 * list (they are cache files, not results of the video), and the clips by video.
 */
export function splitSections<
  T extends { media_id: string; results: readonly { section?: boolean }[] },
>(histories: readonly T[]): { normal: T[]; clips: Record<string, T['results'][number][]> } {
  const clips: Record<string, T['results'][number][]> = {};
  const normal = histories.map((history) => {
    const sections = history.results.filter((row) => row.section);
    if (sections.length === 0) return history;
    clips[history.media_id] = sections;
    return { ...history, results: history.results.filter((row) => !row.section) };
  });
  return { normal, clips };
}
