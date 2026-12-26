import { recordFrontendError } from './api';
import { isNoHandlerError } from './openers';

/**
 * Browsers fire these as window `error` events, but they are layout notices, not
 * crashes: a ResizeObserver callback changed the layout again in the same frame and
 * the browser deferred the rest to the next frame (A2-05).
 */
const BENIGN_ERROR_MESSAGES = [
  /^ResizeObserver loop completed with undelivered notifications/i,
  /^ResizeObserver loop limit exceeded/i,
];

/** True for a window `error` event that is a browser notice, not an uncaught error. */
export function isBenignErrorEvent(event: Pick<ErrorEvent, 'error' | 'message'>): boolean {
  if (event.error instanceof Error) return false;
  const message = String(event.message ?? '').trim();
  // A resource load failure or a notice without text carries nothing to report.
  if (!message) return true;
  return BENIGN_ERROR_MESSAGES.some((pattern) => pattern.test(message));
}

/** Capture only the first unhandled frontend error in this launch. */
export function captureFrontendErrors(target: Window = window): () => void {
  let captured = false;
  const capture = (reason: unknown, fallback = '') => {
    // Never leave the window hidden in theme-loading if a startup or reactive error occurs.
    if (typeof document !== 'undefined') {
      document.documentElement?.classList.remove('theme-loading');
    }
    // Missing desktop opener handlers are shown in place and never kept as crash text (W-27).
    if (isNoHandlerError(reason)) return;
    if (captured) return;
    captured = true;
    const message = reason instanceof Error ? reason.message : String(reason ?? fallback);
    const stack = reason instanceof Error ? (reason.stack ?? '') : '';
    void recordFrontendError(message, stack).catch(() => {});
  };
  const onError = (event: ErrorEvent) => {
    if (isBenignErrorEvent(event)) return;
    capture(event.error, event.message);
  };
  const onRejection = (event: PromiseRejectionEvent) => capture(event.reason);
  target.addEventListener('error', onError);
  target.addEventListener('unhandledrejection', onRejection);
  return () => {
    target.removeEventListener('error', onError);
    target.removeEventListener('unhandledrejection', onRejection);
  };
}
