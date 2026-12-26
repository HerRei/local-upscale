import { errorContextLines } from './errorContext';
import { errorMessageText, plainError } from './plainError';

/**
 * A structured user-facing failure routed to Level 2 (status bar / inline message)
 * and expandable into the Level 3 Details dialog with `Copy details`.
 */
export interface ActionError {
  /** Plain title naming what failed (e.g. "Could not add files"). */
  title: string;
  /** Plain human-readable sentence from `plainError`. Never starts with "Error:". */
  message: string;
  /** Raw technical text for the folded details block and `Copy details`. Empty when none. */
  details: string;
  /** Optional site context lines (model, file type, path) included in `Copy details`. */
  context?: string;
}

export interface MakeActionErrorOptions {
  /** Override plain summary shown to the user (still keeps raw technical details). */
  message?: string;
  /** Extra context lines (model, file type, path) for `Copy details`. */
  context?: string;
}

/** Build a plain, structured `ActionError` from a caught error or plain message. */
export function makeActionError(
  title: string,
  raw: unknown,
  options?: MakeActionErrorOptions,
): ActionError {
  const parsed = plainError(raw);
  const message = options?.message?.trim() || parsed.message;
  const rawDetails = parsed.details || (raw instanceof Error ? errorMessageText(raw).trim() : '');
  const context = options?.context?.trim() ?? '';
  return {
    title: title.trim(),
    message,
    details: rawDetails,
    ...(context ? { context } : {}),
  };
}

/** Single-line text for the status bar's second line (D78) and inline alerts. */
export function formatActionErrorLine(error: Pick<ActionError, 'title' | 'message'>): string {
  const title = error.title.trim();
  const message = error.message.trim();
  if (!title) return message;
  if (!message) return title;
  if (message.toLowerCase().startsWith(title.toLowerCase())) return message;
  return `${title}: ${message}`;
}

/**
 * Full technical payload for the folded `<details>` block and `Copy details` (D76):
 * version, platform, engine, optional site context (model, file type, path) and raw text.
 * Returns empty string when neither raw details nor site context exist.
 */
export function buildErrorDetailsPayload(error: Pick<ActionError, 'details' | 'context'>): string {
  const details = error.details.trim();
  const context = error.context?.trim() ?? '';
  if (!details && !context) return '';
  return [...errorContextLines(), context, details].filter(Boolean).join('\n');
}
