// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
import InlineMessage from './InlineMessage.svelte';
import { resetErrorContext, setErrorContext } from './lib/errorContext';

afterEach(() => {
  cleanup();
  resetErrorContext();
  vi.useRealTimers();
});

describe('InlineMessage', () => {
  it('announces an error as an alert and a warning as a status', () => {
    const { unmount } = render(InlineMessage, { raw: 'Error: disk full' });
    expect(screen.getByRole('alert').textContent).toContain('disk full');
    unmount();
    render(InlineMessage, { raw: 'Low on disk space', tone: 'warning' });
    expect(screen.getByRole('status').textContent).toContain('Low on disk space');
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('never shows a code prefix, and uses the plain message when one is given', () => {
    const { unmount } = render(InlineMessage, { raw: new TypeError('TypeError: x is gone') });
    expect(screen.getByRole('alert').textContent).not.toMatch(/Error:/);
    unmount();
    render(InlineMessage, { raw: 'Error: raw thing', message: 'Could not save the file.' });
    const text = screen.getByRole('alert').textContent ?? '';
    expect(text).toContain('Could not save the file.');
    expect(text).not.toContain('raw thing');
  });

  it('shows the unknown-failure sentence for an empty reason and no Copy details', () => {
    render(InlineMessage, { raw: '' });
    expect(screen.getByRole('alert').textContent).toContain('LocalSR could not finish this.');
    expect(screen.queryByRole('button', { name: 'Copy details' })).toBeNull();
  });

  it('copies context plus the raw text, then reads Copied for 2 s', async () => {
    vi.useFakeTimers();
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    render(InlineMessage, { props: { raw: 'Error: boom', context: 'LocalSR 0.8.0 · macOS' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Copy details' }));
    expect(String(writeText.mock.calls[0][0]).endsWith('LocalSR 0.8.0 · macOS\nError: boom')).toBe(
      true,
    );
    expect(screen.getByRole('button', { name: 'Copied' })).toBeTruthy();
    await vi.advanceTimersByTimeAsync(2000);
    expect(screen.getByRole('button', { name: 'Copy details' })).toBeTruthy();
  });

  it('offers Try again and Try again on CPU only when asked, and disables them while busy', async () => {
    const { unmount } = render(InlineMessage, { raw: 'boom' });
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Try again on CPU' })).toBeNull();
    unmount();
    const again = vi.fn();
    const cpu = vi.fn();
    const view = render(InlineMessage, { raw: 'boom', onTryAgain: again, onTryAgainOnCpu: cpu });
    await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Try again on CPU' }));
    expect(again).toHaveBeenCalledTimes(1);
    expect(cpu).toHaveBeenCalledTimes(1);
    await view.rerender({ busy: true });
    expect(screen.getByRole('button', { name: 'Try again' }).hasAttribute('disabled')).toBe(true);
  });

  it('copies the app version, platform and engine lines, then the site line, then the raw text', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
    setErrorContext({ version: '0.8.0-beta', engine: 'CPU' });
    render(InlineMessage, { props: { raw: 'Error: boom', context: 'Model: HAT-S ×4 (hat_s_x4)' } });
    await fireEvent.click(screen.getByRole('button', { name: 'Copy details' }));
    const lines = String(writeText.mock.calls[0][0]).split('\n');
    expect(lines[0]).toBe('LocalSR 0.8.0-beta');
    expect(lines[1]).toMatch(/^Platform: /);
    expect(lines[2]).toBe('Engine: CPU');
    expect(lines[3]).toBe('Model: HAT-S ×4 (hat_s_x4)');
    expect(lines[4]).toBe('Error: boom');
  });

  it('offers G-8 fix buttons (Safe memory, Upscale at 2×) and custom action lists', async () => {
    const safe = vi.fn();
    const scale2x = vi.fn();
    const choose = vi.fn();
    render(InlineMessage, {
      raw: 'CUDA out of memory',
      ariaLabel: 'Last error',
      onTryAgainWithSafeMemory: safe,
      onUpscaleAt2x: scale2x,
      actions: [{ label: 'Choose folder…', onClick: choose }],
    });
    const alert = screen.getByRole('alert', { name: 'Last error' });
    expect(alert).toBeTruthy();
    await fireEvent.click(screen.getByRole('button', { name: 'Try again with Safe memory' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Upscale at 2×' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Choose folder…' }));
    expect(safe).toHaveBeenCalledTimes(1);
    expect(scale2x).toHaveBeenCalledTimes(1);
    expect(choose).toHaveBeenCalledTimes(1);
  });
});
