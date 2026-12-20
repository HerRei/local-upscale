// @vitest-environment jsdom
import { cleanup, render, screen } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SectionBar from './SectionBar.svelte';
import type { SectionPhase } from './lib/videoSection';

afterEach(cleanup);

const range = { start: 12.4, end: 17.4 };
const callbacks = () => ({
  onClose: vi.fn(),
  onView: vi.fn(),
});
const bar = (phase: SectionPhase, extra: Record<string, unknown> = {}) => {
  const given = { ...callbacks(), ...extra };
  render(SectionBar, { range, phase, ...given });
  return given;
};

describe('SectionBar', () => {
  it('is a group named Preview section with the range, the tip and the close control', async () => {
    const user = userEvent.setup();
    const { onClose } = bar({ kind: 'ready', seconds: null });
    expect(screen.getByRole('group', { name: 'Preview section' })).toBeTruthy();
    expect(screen.getByText('Section 0:12.4 – 0:17.4 · 5.0 s')).toBeTruthy();
    expect(document.getElementById('help-preview-section')?.textContent).toMatch(
      /^Runs your current settings on a short video clip/,
    );
    const close = screen.getByRole('button', { name: 'Close preview' });
    expect(close.getAttribute('title')).toBe('Close (Esc)');
    await user.click(close);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it('ready: the header has no Preview action, with or without an estimate', () => {
    bar({ kind: 'ready', seconds: 40 });
    expect(screen.queryByRole('button', { name: /^Preview · about/ })).toBeNull();
    cleanup();
    bar({ kind: 'ready', seconds: null });
    expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull();
  });

  it('running: the frame and time left, without a Stop action in the header', () => {
    bar({ kind: 'running', frame: 34, frames: 125, seconds: 20 });
    expect(screen.getByText('Frame 34 of 125 · 20 s left')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Preview/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Stop' })).toBeNull();
    cleanup();
    bar({ kind: 'running', frame: 0, frames: 125, seconds: null });
    expect(screen.getByText('Frame 0 of 125')).toBeTruthy();
  });

  it('done: Showing with Original, Split and Result, Split pressed, and a view per press', async () => {
    const user = userEvent.setup();
    const { onView } = bar({ kind: 'done', stale: false, seconds: 40 }, { view: 'split' });
    const group = screen.getByRole('group', { name: 'Showing' });
    expect(
      ['Original', 'Split', 'Result'].map((name) =>
        screen.getByRole('button', { name }).getAttribute('aria-pressed'),
      ),
    ).toEqual(['false', 'true', 'false']);
    expect(group).toBeTruthy();
    expect(screen.queryByText('Out of date')).toBeNull();
    expect(screen.queryByRole('button', { name: /^Preview/ })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Result' }));
    expect(onView).toHaveBeenCalledWith('enhanced');
    await user.click(screen.getByRole('button', { name: 'Original' }));
    expect(onView).toHaveBeenCalledWith('original');
  });

  it('done and out of date: the chips stay without a Preview again action', () => {
    bar({ kind: 'done', stale: true, seconds: null });
    expect(screen.getByRole('group', { name: 'Showing' })).toBeTruthy();
    expect(screen.getByText('Out of date')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Preview again' })).toBeNull();
  });

  it('failed: Preview failed. with the sentence as its title, without Try again', () => {
    bar({ kind: 'failed', error: 'The section ends after the last frame.' });
    const failed = screen.getByText('Preview failed.');
    expect(failed.getAttribute('title')).toBe('The section ends after the last frame.');
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  });

  it('failed: the reason is text in the bar, not only a title', () => {
    bar({ kind: 'failed', error: 'download and verify the selected model first' });
    expect(screen.getByText('download and verify the selected model first')).toBeTruthy();
  });

  it('ready with models to download: no run button in the header', () => {
    bar({ kind: 'ready', seconds: 40, download: '2 MB' });
    expect(screen.queryByRole('button', { name: 'Download 2 MB, then preview' })).toBeNull();
  });

  it('nothing to run: the panel’s own line, and no button to run', () => {
    bar({ kind: 'empty', reason: 'Nothing to run. Pick what to fix.' });
    expect(screen.getByText('Nothing to run. Pick what to fix.')).toBeTruthy();
    expect(screen.queryByRole('button', { name: /^Preview/ })).toBeNull();
    expect(screen.getByRole('button', { name: 'Close preview' })).toBeTruthy();
  });

  it('a cancelled preview shows no failure', () => {
    bar({ kind: 'failed', error: 'Cancelled by the user.' });
    expect(screen.queryByText('Preview failed.')).toBeNull();
    expect(screen.queryByText(/Cancelled by the user/)).toBeNull();
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull();
  });
});
