// @vitest-environment jsdom
import { describe, expect, it, vi } from 'vitest';
import { captureFrontendErrors } from './frontendErrors';

vi.mock('./api', () => ({
  recordFrontendError: vi.fn().mockResolvedValue(undefined),
}));

describe('captureFrontendErrors', () => {
  it('clears html.theme-loading immediately when an unhandled error or rejection fires', () => {
    document.documentElement.classList.add('theme-loading');
    const dispose = captureFrontendErrors(window);
    try {
      window.dispatchEvent(new ErrorEvent('error', { error: new Error('boom') }));
      expect(document.documentElement.classList.contains('theme-loading')).toBe(false);

      document.documentElement.classList.add('theme-loading');
      const rejection = new Event('unhandledrejection') as PromiseRejectionEvent;
      Object.defineProperty(rejection, 'reason', { value: new Error('async boom') });
      window.dispatchEvent(rejection);
      expect(document.documentElement.classList.contains('theme-loading')).toBe(false);
    } finally {
      dispose();
    }
  });

  it('an opener failure is not kept as a crash report', async () => {
    const { recordFrontendError } = await import('./api');
    vi.mocked(recordFrontendError).mockClear();
    const dispose = captureFrontendErrors(window);
    try {
      const rejection = new Event('unhandledrejection') as PromiseRejectionEvent;
      Object.defineProperty(rejection, 'reason', {
        value: { code: 'no_handler', path_or_url: '/tmp/out.png' },
      });
      window.dispatchEvent(rejection);
      expect(recordFrontendError).not.toHaveBeenCalled();

      // A genuine unhandled error afterwards is still captured.
      window.dispatchEvent(new ErrorEvent('error', { error: new Error('real crash') }));
      expect(recordFrontendError).toHaveBeenCalledTimes(1);
    } finally {
      dispose();
    }
  });

  it('a ResizeObserver loop notice is not kept as a crash report (A2-05)', async () => {
    const { recordFrontendError } = await import('./api');
    vi.mocked(recordFrontendError).mockClear();
    const dispose = captureFrontendErrors(window);
    try {
      window.dispatchEvent(
        new ErrorEvent('error', {
          message: 'ResizeObserver loop completed with undelivered notifications.',
          error: null,
        }),
      );
      window.dispatchEvent(
        new ErrorEvent('error', { message: 'ResizeObserver loop limit exceeded' }),
      );
      window.dispatchEvent(new ErrorEvent('error', { message: '' }));
      expect(recordFrontendError).not.toHaveBeenCalled();

      // The notice must not use up the one report per launch.
      window.dispatchEvent(
        new ErrorEvent('error', { error: new Error('real crash'), message: 'real crash' }),
      );
      expect(recordFrontendError).toHaveBeenCalledTimes(1);
      expect(vi.mocked(recordFrontendError).mock.calls[0][0]).toBe('real crash');
    } finally {
      dispose();
    }
  });
});
