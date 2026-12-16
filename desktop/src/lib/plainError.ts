/**
 * The one place where a raw failure becomes text a person reads. Every visible error goes through
 * `plainError`: no code prefix ("Error:", "TypeError:", "network error:") ever reaches the screen,
 * and the raw text stays available as the `Copy details` payload.
 */

export interface PlainError {
  /** One plain sentence for the screen. Never starts with a code prefix. */
  message: string;
  /** The raw text, for `Copy details` and a folded details block. Empty when there was none. */
  details: string;
}

export const UNKNOWN_FAILURE = 'LocalSR could not finish this.';

const RAW_FFMPEG_STDERR =
  /\[[\w.,/#-]+\s*@\s*0x[0-9a-f]+\]|Conversion failed!|Error (?:while )?(?:opening|initializing) (?:encoder|output stream)/i;

const CODE_PREFIX =
  /^(?:Uncaught\s+)?(?:[A-Za-z_][\w.]*(?:Error|Exception)|network error|I\/O error|error)\s*:\s*/i;

export function errorMessageText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function rawText(raw: unknown): string {
  if (raw == null) return '';
  if (typeof raw === 'string') return raw;
  if (raw instanceof Error) return raw.message || raw.name;
  if (typeof raw === 'object') {
    const message = (raw as { message?: unknown }).message;
    return typeof message === 'string' ? message : '';
  }
  return String(raw);
}

function stripPrefixes(text: string): string {
  let out = text.trim();
  for (let i = 0; i < 8; i += 1) {
    const next = out.replace(CODE_PREFIX, '');
    if (next === out) break;
    out = next.trim();
  }
  return out;
}

function sentence(text: string): string {
  return /[.!?]$/.test(text) ? text : `${text}.`;
}

/** Turn any thrown value or host message into plain text plus the raw details. */
export function plainError(raw: unknown, fallback: string = UNKNOWN_FAILURE): PlainError {
  const details = rawText(raw).trim();
  const text = stripPrefixes(details);
  if (!text) return { message: fallback, details };

  const externalFfmpeg = /^External FFmpeg failed during ([^:]+):/i.exec(text);
  if (externalFfmpeg) {
    const stage = externalFfmpeg[1].toLowerCase();
    if (stage.includes('encode')) {
      return {
        message: 'FFmpeg could not encode the video; try another codec or format.',
        details,
      };
    }
    if (stage.includes('decode')) {
      return { message: 'FFmpeg could not read the source video.', details };
    }
    return { message: 'FFmpeg could not finish exporting the video.', details };
  }
  if (RAW_FFMPEG_STDERR.test(text)) {
    const beforeBracket = text.split(RAW_FFMPEG_STDERR)[0]?.trim() ?? '';
    const cleaned = beforeBracket.replace(/[:;\s]+$/, '');
    if (cleaned && !/^(?:ffmpeg|external ffmpeg)/i.test(cleaned)) {
      const first = cleaned.split(/\r?\n/)[0].trim();
      if (first) return { message: sentence(first), details };
    }
    return { message: 'Could not export the video with the chosen codec or format.', details };
  }
  if (/Traceback \(most recent call last\):/.test(text)) {
    const lines = text
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const last = stripPrefixes(lines.at(-1) ?? '');
    return { message: last || 'Could not finish the job.', details };
  }
  if (/error sending request|dns error|timed out|connection refused/i.test(text)) {
    return {
      message: 'Could not reach the download server. Check your internet connection and try again.',
      details,
    };
  }
  if (/[\r\n]/.test(text)) {
    const first = text
      .split(/\r?\n/)
      .map((line) => stripPrefixes(line))
      .find(Boolean);
    return { message: first ?? fallback, details };
  }
  return { message: text, details };
}

/** The sentence for a job that failed at its turn, from the code the host sends (EQ-7). Empty
 *  when there is none: the caller then falls back to the plain form of the host's text. */
export function jobFailureSentence(
  code:
    | 'memory_at_start'
    | 'source_changed'
    | 'path_not_allowed'
    | 'model_missing'
    | 'folder_not_writable'
    | 'cannot_run'
    | undefined,
  job: { name: string },
): string {
  switch (code) {
    case 'memory_at_start':
      return "There was not enough free memory when this job's turn came. Close other apps and try again, or choose a smaller model or size.";
    case 'source_changed':
      return `${job.name} was changed or moved after this job was added. Add it again.`;
    case 'path_not_allowed':
      return 'This file is no longer in a folder LocalSR may use. Add it again.';
    case 'model_missing':
      return 'The model for this job is no longer installed. Download it and add the job again.';
    case 'folder_not_writable':
      return "The folder for this result can't be written to any more. Choose another folder and add the job again.";
    case 'cannot_run':
      return 'This job cannot run. Add it to the queue again.';
    default:
      return '';
  }
}

/** Plain sentence for a file that failed to probe, using the host's C20 code when present (W-22 #7, #14). */
export function probeErrorSentence(media: {
  name: string;
  error?: string;
  probe_error_code?: string;
}): string {
  switch (media.probe_error_code) {
    case 'no_video':
      return `${media.name} has no picture, only sound.`;
    case 'video_as_image':
      return `${media.name} is a video with a picture's ending. Rename it to .mp4 or .mov and add it again.`;
    default:
      return media.error || '';
  }
}

/** Whether retrying probe makes sense for this failure (false for audio-only or renamed video files). */
export function probeErrorAllowsRetry(media: { probe_error_code?: string }): boolean {
  return media.probe_error_code !== 'no_video' && media.probe_error_code !== 'video_as_image';
}
