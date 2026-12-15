import { recordFrontendError } from './api';
import { isNoHandlerError } from './openers';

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
  const onError = (event: ErrorEvent) => capture(event.error, event.message);
  const onRejection = (event: PromiseRejectionEvent) => capture(event.reason);
  target.addEventListener('error', onError);
  target.addEventListener('unhandledrejection', onRejection);
  return () => {
    target.removeEventListener('error', onError);
    target.removeEventListener('unhandledrejection', onRejection);
  };
}
