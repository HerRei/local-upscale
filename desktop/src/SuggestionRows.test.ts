// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SuggestionRows from './SuggestionRows.svelte';
import { demoSnapshot } from './lib/demo';
import type { AppSnapshot, AutopilotPlan, MediaItem, UiSettings } from './lib/types';

afterEach(cleanup);

const photo = (id: string, name: string): MediaItem =>
  ({
    id,
    name,
    path: `/photos/${name}`,
    kind: 'image',
    width: 4000,
    height: 3000,
    selected: true,
  }) as MediaItem;

function plan(fields: Partial<AutopilotPlan> = {}): AutopilotPlan {
  return {
    plan_id: 'p1',
    media_id: 'a',
    quality: 'best',
    data_version: 'v',
    measured: true,
    check: 'not_checked',
    findings: [],
    regions: [],
    state: 'none',
    reason: { code: 'not_checked', args: {} },
    notes: [],
    added_cost: 0,
    download_bytes: 0,
    ...fields,
  };
}

const found: Partial<AutopilotPlan> = {
  check: 'checked',
  findings: [
    {
      defect: 'noise',
      level: 'strong',
      severity: 0.8,
      sure: true,
      evidence: { iso: 6400, crops_over: 8 },
    },
  ],
  state: 'suggest',
  change: { fix: 'noise', model_id: 'nafnet_sidd_width64', strength: 1 },
  reason: { code: 'found', args: { defect: 'noise', level: 'strong' } },
};

function props(autopilot: AutopilotPlan | undefined, settings: Partial<UiSettings> = {}) {
  const snapshot: AppSnapshot = demoSnapshot();
  snapshot.media = [photo('a', 'IMG_0412.jpg'), photo('other', 'IMG_0001.jpg')];
  snapshot.runtime = { ...snapshot.runtime, autopilot };
  return {
    snapshot,
    settings: {
      ...snapshot.settings,
      task: 'upscale',
      suggestions: true,
      ...settings,
    } as UiSettings,
    selectedMedia: snapshot.media[0],
    qualityName: 'Best',
    check: vi.fn().mockResolvedValue(undefined),
    download: vi.fn(),
    use: vi.fn().mockResolvedValue(undefined),
    undo: vi.fn().mockResolvedValue(undefined),
  };
}

describe('Suggestions in YOUR PHOTO', () => {
  it('draws nothing without a plan', () => {
    render(SuggestionRows, props(undefined));
    expect(screen.queryByRole('group', { name: 'Suggestions' })).toBeNull();
  });

  it('Check this photo asks for this photo and changes nothing else', async () => {
    const user = userEvent.setup();
    const start = props(plan());
    render(SuggestionRows, start);
    expect(screen.getByText('Found')).toBeTruthy();
    expect(screen.queryByText('Suggested')).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Check this photo' }));
    expect(start.check).toHaveBeenCalledExactlyOnceWith('a');
    expect(start.use).not.toHaveBeenCalled();
  });

  it('a refused check says what the host said, and goes when the plan changes', async () => {
    const user = userEvent.setup();
    const start = props(plan());
    start.check.mockRejectedValue(
      new Error('A job is running on the CPU. Check this photo when it has finished.'),
    );
    const view = render(SuggestionRows, start);
    await user.click(screen.getByRole('button', { name: 'Check this photo' }));
    expect((await screen.findByRole('alert')).textContent).toContain('A job is running on the CPU');
    await view.rerender({
      snapshot: {
        ...start.snapshot,
        runtime: {
          ...start.snapshot.runtime,
          autopilot: plan({ plan_id: 'p2', check: 'checking' }),
        },
      },
    });
    expect(screen.queryByRole('alert')).toBeNull();
    expect(screen.getByText('Checking this photo…')).toBeTruthy();
  });

  it('shows the finding, the exact change and what it costs; Use applies that plan only', async () => {
    const user = userEvent.setup();
    const start = props(plan({ ...found, download_bytes: 464_000_000 }));
    render(SuggestionRows, start);
    expect(screen.getByText('Strong noise')).toBeTruthy();
    expect(screen.getByText(/^Tick Noise · .* · Full$/)).toBeTruthy();
    expect(screen.getByText(/464 MB download/)).toBeTruthy();
    // Showing it changed nothing.
    expect(start.use).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: 'Use' }));
    expect(start.use).toHaveBeenCalledExactlyOnceWith('p1');
  });

  it('the ? behind Found lists the evidence', () => {
    render(SuggestionRows, props(plan({ ...found, regions: Array(9).fill({}) as never })));
    const tip = document.querySelector('.help-tip-text') as HTMLElement;
    expect(tip.textContent).toContain('ISO 6400 in the file');
  });

  it('a refused Use says why and leaves the plan on screen', async () => {
    const user = userEvent.setup();
    const start = props(plan(found));
    start.use.mockRejectedValue(new Error('The photo or the settings changed. Check again.'));
    render(SuggestionRows, start);
    await user.click(screen.getByRole('button', { name: 'Use' }));
    expect((await screen.findByRole('alert')).textContent).toContain('Check again');
    expect(screen.getByRole('button', { name: 'Use' })).toBeTruthy();
  });

  it('Use and Undo are off while the queue runs', () => {
    render(SuggestionRows, {
      ...props(plan(found)),
      locked: true,
      lockedTitle: 'Finish or cancel the run to change settings.',
    });
    const use = screen.getByRole('button', { name: 'Use' }) as HTMLButtonElement;
    expect(use.disabled).toBe(true);
    expect(use.title).toBe('Finish or cancel the run to change settings.');
  });

  it('In use for this photo has an Undo that asks the host to put the fields back', async () => {
    const user = userEvent.setup();
    const start = props(
      plan({
        ...found,
        state: 'matches',
        applied: { media_id: 'a', plan_id: 'p0', fields: { fix: 'noise', model_id: 'm' } },
      }),
    );
    render(SuggestionRows, start);
    expect(screen.getByText('In use for this photo')).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Use' })).toBeNull();
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(start.undo).toHaveBeenCalledOnce();
  });

  it('a suggestion for another photo is named above, with its own Undo', () => {
    const start = props(
      plan({
        ...found,
        state: 'matches',
        applied: { media_id: 'other', plan_id: 'p0', fields: { fix: 'noise', model_id: 'm' } },
      }),
      { fix_stages: [{ fix: 'noise', model_id: 'm' }] },
    );
    render(SuggestionRows, start);
    expect(screen.getByText('Noise was suggested for IMG_0001.jpg')).toBeTruthy();
    expect(screen.getByText('Already matches')).toBeTruthy();
    expect(screen.getAllByRole('button', { name: 'Undo' })).toHaveLength(1);
  });

  it('the time a change adds comes from this computer’s measured speeds', async () => {
    const start = props(plan(found));
    const loadSpeeds = vi.fn().mockResolvedValue({
      speeds: [
        {
          model_id: 'nafnet_sidd_width64',
          unit: 'megapixel',
          seconds: 15,
          backend: 'cpu',
          updated: 1,
        },
      ],
      runs: [],
    });
    render(SuggestionRows, { ...start, loadSpeeds });
    // 12 MP at 15 s per megapixel: three minutes.
    await waitFor(() => expect(screen.getByText(/adds about 3 min/)).toBeTruthy());
    expect(loadSpeeds).toHaveBeenCalledWith(start.settings.device_id);
  });

  it('the missing helper model offers its download, never a check', async () => {
    const user = userEvent.setup();
    const start = props(
      plan({
        check: 'model_missing',
        reason: { code: 'model_missing', args: { model_id: 'localsr_diagnosis_v1' } },
        download_bytes: 9_000_000,
      }),
    );
    render(SuggestionRows, start);
    await user.click(screen.getByRole('button', { name: /Check this photo · .* download/ }));
    expect(start.download).toHaveBeenCalledExactlyOnceWith('localsr_diagnosis_v1');
    expect(start.check).not.toHaveBeenCalled();
  });
});
