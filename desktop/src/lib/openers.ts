import { translate, type Translator } from './i18n';
import { plainError } from './plainError';
import type { OpenTargetError } from './types';

export const OPENER_FEEDBACK_MS = 6000;
export const COPIED_FEEDBACK_MS = 2000;

export type OpenerKind = 'file' | 'link';

export interface OpenerFeedbackState {
  noHandler: boolean;
  message: string;
  copyTarget?: string;
  copyLabel?: string;
}

function parseJsonObject(value: string): Record<string, unknown> | null {
  const trimmed = value.trim();
  if (!trimmed.startsWith('{') || !trimmed.endsWith('}')) return null;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return parsed && typeof parsed === 'object' ? (parsed as Record<string, unknown>) : null;
  } catch {
    return null;
  }
}

/** Recognise a coded `{ code: 'no_handler', path_or_url }` opener error from the host (C21). */
export function extractNoHandlerError(error: unknown): OpenTargetError | null {
  let candidate: Record<string, unknown> | null = null;
  if (typeof error === 'string') {
    candidate = parseJsonObject(error);
  } else if (error instanceof Error) {
    candidate = parseJsonObject(error.message);
  } else if (error && typeof error === 'object') {
    candidate = error as Record<string, unknown>;
  }
  if (!candidate) return null;
  if (candidate.code === 'no_handler' && typeof candidate.path_or_url === 'string') {
    return { code: 'no_handler', path_or_url: candidate.path_or_url };
  }
  return null;
}

export function isNoHandlerError(error: unknown): error is OpenTargetError {
  return extractNoHandlerError(error) !== null;
}

/** Turn an opener rejection into in-place status copy and, for missing handlers, a copy target. */
export function parseOpenerError(
  error: unknown,
  kind: OpenerKind,
  tr: Translator = translate,
): OpenerFeedbackState {
  const coded = extractNoHandlerError(error);
  const fallback = kind === 'file' ? tr('opener.noFileManager') : tr('opener.noBrowser');
  if (coded) {
    return kind === 'file'
      ? {
          noHandler: true,
          message: fallback,
          copyTarget: coded.path_or_url,
          copyLabel: tr('opener.copyPath'),
        }
      : {
          noHandler: true,
          message: fallback,
          copyTarget: coded.path_or_url,
          copyLabel: tr('opener.copyLink'),
        };
  }
  return {
    noHandler: false,
    message: plainError(error, fallback).message,
  };
}
