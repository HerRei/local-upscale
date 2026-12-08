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
});
