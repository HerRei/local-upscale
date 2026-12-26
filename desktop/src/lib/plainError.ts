import { backendDetail, splitModelNamePrefix } from './backendText';
import { translate, type MessageKey, type TranslationParams, type Translator } from './i18n';
import { systemPlatform, type FfmpegPlatform } from './platform';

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

const CODED_BACKEND_ERROR_KEYS: readonly MessageKey[] = [
  'errors.host.chooseAtLeastOneMedia',
  'errors.host.chooseCustomEditFiles',
  'errors.host.editDeviceUnavailable',
  'errors.host.editQuickNeedsLightning',
  'errors.host.editRequiresGpu',
  'errors.host.engineNotReady',
  'errors.host.engineNotStarted',
  'errors.host.failedJobNotFound',
  'errors.host.fileTypeNotOpened',
  'errors.host.imageNoCompletedOutput',
  'errors.host.jobTypeCannotRetry',
  'errors.host.mediaMissing',
  'errors.host.mediaNotAvailable',
  'errors.host.missingCheckpoint',
  'errors.host.modelFolderActiveDownloads',
  'errors.host.modelFolderActiveJob',
  'errors.host.modelFolderPreparingModels',
  'errors.host.modelFolderQueuedJobs',
  'errors.host.modelNotDownloading',
  'errors.host.modelNotInstalled',
  'errors.host.paintMarksFirst',
  'errors.host.recipeLimitReached',
  'errors.host.runBenchmarkBeforeExport',
  'errors.host.selectedImageNotQueued',
  'errors.host.singleModeOneMedia',
  'errors.host.sourceMediaMissing',
  'errors.host.taskMediaMismatch',
  'errors.host.unreadableCheckpoint',
  'errors.host.updateInstalling',
  'errors.host.videoNoAudio',
  'errors.host.waitWorkerReady',
  'errors.worker.busy',
  'errors.worker.invalidPhotoBatch',
  'errors.worker.jobAlreadyRunning',
  'errors.worker.previewTimeout',
  'errors.worker.resultPictureUnavailable',
];

const CODED_BACKEND_ERROR_SET: ReadonlySet<string> = new Set(CODED_BACKEND_ERROR_KEYS);
const FILE_TYPE_NOT_OPENED_KEY = 'errors.host.fileTypeNotOpened' as const;
const FILE_TYPE_NOT_OPENED_LEGACY_STRINGS: ReadonlySet<string> = new Set([
  'this file type is not opened from localsr; use show in finder or show in folder instead',
  'this file type is not opened from localsr; use show in finder instead',
  'this file type is not opened from localsr; use show in folder instead',
]);

function revealActionLabel(platform: FfmpegPlatform, tr: Translator): string {
  return platform === 'macos' ? tr('outputs.row.showInFinder') : tr('outputs.row.showInFolder');
}

const RAW_FFMPEG_STDERR =
  /\[[\w.,/#-]+\s*@\s*0x[0-9a-f]+\]|Conversion failed!|Error (?:while )?(?:opening|initializing) (?:encoder|output stream)/i;

const CODE_PREFIX =
  /^(?:Uncaught\s+)?(?:[A-Za-z_][\w.]*(?:Error|Exception)|network error|I\/O error|error)\s*:\s*/i;

export function errorMessageText(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function extractCodedParams(raw: unknown): TranslationParams | undefined {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return undefined;
  const out: TranslationParams = {};
  let hasAny = false;
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (typeof value === 'string' || typeof value === 'number') {
      out[key] = value;
      hasAny = true;
    }
  }
  return hasAny ? out : undefined;
}

function parseCodedError(
  raw: unknown,
  tr: Translator,
  platform: FfmpegPlatform,
): PlainError | null {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  const obj = raw as { code?: unknown; params?: unknown; detail?: unknown };
  if (typeof obj.code !== 'string' || !CODED_BACKEND_ERROR_SET.has(obj.code)) return null;
  const params = extractCodedParams(obj.params);
  const resolvedParams =
    obj.code === FILE_TYPE_NOT_OPENED_KEY && !params?.action
      ? { ...params, action: revealActionLabel(platform, tr) }
      : params;
  const message = tr(obj.code as MessageKey, resolvedParams);
  const detail = typeof obj.detail === 'string' ? obj.detail.trim() : '';
  return { message, details: detail || message };
}

function rawText(raw: unknown): string {
  if (raw == null) return '';
  if (typeof raw === 'string') return raw;
  if (raw instanceof Error) return raw.message || raw.name;
  if (typeof raw === 'object') {
    const obj = raw as { message?: unknown; detail?: unknown };
    if (typeof obj.message === 'string') return obj.message;
    if (typeof obj.detail === 'string') return obj.detail;
    return '';
  }
  return String(raw);
}

function longerDetail(raw: unknown): string {
  if (!raw || typeof raw !== 'object' || raw instanceof Error) return '';
  const obj = raw as { message?: unknown; detail?: unknown };
  return typeof obj.message === 'string' && typeof obj.detail === 'string' ? obj.detail.trim() : '';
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
export function plainError(
  raw: unknown,
  fallback?: string,
  tr: Translator = translate,
  platform: FfmpegPlatform = systemPlatform(),
): PlainError {
  const coded = parseCodedError(raw, tr, platform);
  if (coded) return coded;

  const resolvedFallback = fallback ?? tr('errors.plain.unknownFailure');
  const shown = rawText(raw).trim();
  // A host message with its own longer `detail` (every file of a refused drop) keeps that for
  // Details; the screen shows `message`.
  const details = longerDetail(raw) || shown;
  const text = stripPrefixes(shown);
  if (!text) return { message: resolvedFallback, details };
  // A persisted job can contain only the English detail of a coded error. Recognize
  // those exact older messages, including the parameterized file/model names.
  // Older builds wrote some of them in lower case without the full stop.
  const loose = (value: string) => value.replace(/\.$/, '').toLowerCase();
  if (FILE_TYPE_NOT_OPENED_LEGACY_STRINGS.has(loose(text))) {
    return {
      message: tr(FILE_TYPE_NOT_OPENED_KEY, { action: revealActionLabel(platform, tr) }),
      details,
    };
  }
  for (const key of CODED_BACKEND_ERROR_KEYS) {
    const english = translate(key, undefined, 'en');
    if (english === text || loose(english) === loose(text)) return { message: tr(key), details };
    const token = '{{name}}';
    if (english.startsWith(token) && text.endsWith(english.slice(token.length))) {
      const name = text.slice(0, -english.slice(token.length).length);
      if (name) return { message: tr(key, { name }), details };
    }
  }
  const localized = backendDetail(text, tr);
  if (localized !== text) return { message: localized, details };
  // A download error carries the model's name in front (downloads.rs with_model_name).
  const named = splitModelNamePrefix(text, tr);
  if (named) return { message: tr('backend.format.namedDetail', named), details };

  const externalFfmpeg = /^External FFmpeg failed during ([^:]+):/i.exec(text);
  if (externalFfmpeg) {
    const stage = externalFfmpeg[1].toLowerCase();
    if (stage.includes('encode')) {
      return {
        message: tr('errors.plain.ffmpegEncode'),
        details,
      };
    }
    if (stage.includes('decode')) {
      return { message: tr('errors.plain.ffmpegDecode'), details };
    }
    return { message: tr('errors.plain.ffmpegExport'), details };
  }
  if (RAW_FFMPEG_STDERR.test(text)) {
    const beforeBracket = text.split(RAW_FFMPEG_STDERR)[0]?.trim() ?? '';
    const cleaned = beforeBracket.replace(/[:;\s]+$/, '');
    if (cleaned && !/^(?:ffmpeg|external ffmpeg)/i.test(cleaned)) {
      const first = cleaned.split(/\r?\n/)[0].trim();
      if (first) return { message: sentence(first), details };
    }
    return { message: tr('errors.plain.videoExportCodec'), details };
  }
  if (/Traceback \(most recent call last\):/.test(text)) {
    const lines = text
      .split(/\r?\n/)
      .map((line) => line.trim())
      .filter(Boolean);
    const last = stripPrefixes(lines.at(-1) ?? '');
    return { message: last || tr('errors.plain.jobFinish'), details };
  }
  if (/error sending request|dns error|timed out|connection refused/i.test(text)) {
    return {
      message: tr('errors.plain.downloadUnreachable'),
      details,
    };
  }
  if (/[\r\n]/.test(text)) {
    const first = text
      .split(/\r?\n/)
      .map((line) => stripPrefixes(line))
      .find(Boolean);
    return { message: first ?? resolvedFallback, details };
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
  tr: Translator = translate,
): string {
  switch (code) {
    case 'memory_at_start':
      return tr('errors.job.memoryAtStart');
    case 'source_changed':
      return tr('errors.job.sourceChanged', { name: job.name });
    case 'path_not_allowed':
      return tr('errors.job.pathNotAllowed');
    case 'model_missing':
      return tr('errors.job.modelMissing');
    case 'folder_not_writable':
      return tr('errors.job.folderNotWritable');
    case 'cannot_run':
      return tr('errors.job.cannotRun');
    default:
      return '';
  }
}

/** Plain sentence for a file that failed to probe, using the host's C20 code when present (W-22 #7, #14). */
export function probeErrorSentence(
  media: {
    name: string;
    error?: string;
    probe_error_code?: string;
  },
  tr: Translator = translate,
): string {
  switch (media.probe_error_code) {
    case 'no_video':
      return tr('errors.probe.noVideo', { name: media.name });
    case 'video_as_image':
      return tr('errors.probe.videoAsImage', { name: media.name });
    default:
      return media.error ? plainError(media.error, '', tr).message : '';
  }
}

/** Whether retrying probe makes sense for this failure (false for audio-only or renamed video files). */
export function probeErrorAllowsRetry(media: { probe_error_code?: string }): boolean {
  return media.probe_error_code !== 'no_video' && media.probe_error_code !== 'video_as_image';
}
