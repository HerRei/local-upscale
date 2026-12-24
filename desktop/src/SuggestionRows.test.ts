// @vitest-environment jsdom
import { cleanup, render, screen, waitFor } from '@testing-library/svelte';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';
import SuggestionRows from './SuggestionRows.svelte';
import { demoSnapshot } from './lib/demo';
import type {
  AppSnapshot,
  AutopilotPlan,
  MediaItem,
  ModelDownloadStatus,
  UiSettings,
} from './lib/types';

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
    download: vi.fn().mockResolvedValue(undefined),
    cancelDownload: vi.fn().mockResolvedValue(undefined),
    use: vi.fn().mockResolvedValue(undefined),
    undo: vi.fn().mockResolvedValue(undefined),
  };
}

describe('Suggestions in YOUR PHOTO', () => {
  it('opens Why this plan and remembers it for the next photo', async () => {
    localStorage.removeItem('localsr.suggest.why.v1');
    const user = userEvent.setup();
    const start = props(
      plan({
        ...found,
        explain: [
          {
            element: 'upscaler',
            action: 'set',
            chosen: 'photo',
            because: [{ code: 'content_fit', args: { content: 'photo' } }],
            rejected: [],
          },
        ],
      }),
    );
    const view = render(SuggestionRows, { ...start, card: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    const toggle = await screen.findByRole('button', { name: /Why this plan/ });
    expect(toggle.getAttribute('aria-expanded')).toBe('false');
    expect(toggle.textContent?.trim()).toBe('Why this plan');
    expect(toggle.querySelector('svg[aria-hidden="true"]')).toBeTruthy();
    await user.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    expect(toggle.textContent?.trim()).toBe('Why this plan');
    expect(localStorage.getItem('localsr.suggest.why.v1')).toBe('true');
  });
  it('keeps the old card when explanations and alternatives are absent', async () => {
    const start = props(plan(found));
    const view = render(SuggestionRows, { ...start, card: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    expect(await screen.findByRole('button', { name: 'Use' })).toBeTruthy();
    expect(screen.queryByRole('button', { name: /Why this plan/ })).toBeNull();
    expect(screen.queryByText('Instead')).toBeNull();
  });

  it('restores the disclosure when a new card is mounted', async () => {
    localStorage.setItem('localsr.suggest.why.v1', 'true');
    const start = props(
      plan({
        ...found,
        explain: [
          {
            element: 'step:faces',
            action: 'skip',
            because: [{ code: 'faces_sharp', args: { count: 1 } }],
            rejected: [],
          },
        ],
      }),
    );
    const view = render(SuggestionRows, { ...start, card: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    expect(
      (await screen.findByRole('button', { name: /Why this plan/ })).getAttribute('aria-expanded'),
    ).toBe('true');
    expect(screen.getByText('Left off: the one face is large and sharp.')).toBeTruthy();
    localStorage.removeItem('localsr.suggest.why.v1');
  });

  it('uses the quicker alternative ID and shows Undo after a refreshed main plan', async () => {
    const user = userEvent.setup();
    const estimate = (seconds: number) => ({
      seconds,
      low: seconds,
      high: seconds,
      source: 'probe' as const,
      measured_at: null,
      parts: [],
    });
    const alternative = {
      kind: 'quicker',
      plan_id: 'q1',
      change: found.change!,
      estimate: estimate(120),
      main_estimate: estimate(540),
      saved_seconds: 420,
      download_bytes: 0,
      sets_preset: 'quick',
      notes: [],
    };
    const start = props(plan({ ...found, alternatives: [alternative] }));
    const view = render(SuggestionRows, { ...start, card: true, previewOffered: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    expect(await screen.findByText(/Quicker · about 2 min instead of 9 min/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Use the quicker plan' }));
    expect(start.use).toHaveBeenCalledExactlyOnceWith('q1');
    const applied = props(
      plan({ ...found, applied: { media_id: 'a', plan_id: 'q1', kind: 'quicker', fields: {} } }),
    );
    await view.rerender({ ...applied, card: true });
    expect(await screen.findByText('Quicker plan in use')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(applied.undo).toHaveBeenCalledOnce();
  });

  it.each([
    ['single fix', found.change!],
    ['multi-field recipe', { ...found.change!, output_scale: 2, content: 'photo' as const }],
  ])('uses and undoes a %s with the same card wording', async (_kind, change) => {
    const user = userEvent.setup();
    const start = props(plan({ ...found, change }));
    const view = render(SuggestionRows, { ...start, card: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    await user.click(await screen.findByRole('button', { name: 'Use' }));
    expect(start.use).toHaveBeenCalledExactlyOnceWith('p1');
    expect(screen.queryByText('Apply recipe')).toBeNull();

    const applied = props(
      plan({
        ...found,
        change,
        state: 'matches',
        applied: { media_id: 'a', plan_id: 'p1', fields: { fix: 'noise' } },
      }),
    );
    await view.rerender({ ...applied, card: true });
    await user.click(await screen.findByRole('button', { name: 'Undo' }));
    expect(applied.undo).toHaveBeenCalledOnce();
  });

  it('the recipe card uses Use and reports a failed use as a suggestion', async () => {
    const user = userEvent.setup();
    const start = props(plan(found));
    start.use.mockRejectedValue(new Error('failed'));
    const view = render(SuggestionRows, { ...start, card: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    await user.click(await screen.findByRole('button', { name: 'Use' }));
    expect(start.use).toHaveBeenCalledExactlyOnceWith('p1');
    expect(await screen.findByText('Could not use the suggestion.')).toBeTruthy();
    expect(screen.queryByText('Apply recipe')).toBeNull();
  });

  it('draws nothing without a plan', () => {
    render(SuggestionRows, props(undefined));
    expect(screen.queryByRole('group', { name: 'Suggestions' })).toBeNull();
  });

  it('uses the plan estimate without requesting local model speeds', async () => {
    const start = props(
      plan({
        ...found,
        estimate: {
          seconds: 180,
          low: 120,
          high: 480,
          source: 'catalog',
          measured_at: null,
          parts: [],
          class_name: 'Apple class',
        },
      }),
    );
    const loadSpeeds = vi.fn();
    const view = render(SuggestionRows, { ...start, card: true, loadSpeeds });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    expect(await screen.findByText('adds about 2 to 8 min · estimate')).toBeTruthy();
    expect(loadSpeeds).not.toHaveBeenCalled();
  });

  it('offers the no-time explanation for an explicit empty host estimate', async () => {
    const start = props(plan({ ...found, estimate: null }));
    const view = render(SuggestionRows, { ...start, card: true });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    const line = await screen.findByText('No time yet');
    expect(line.getAttribute('title')).toContain('LocalSR has not timed this on');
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
    expect((await screen.findByRole('status')).textContent).toContain(
      'A job is running on the CPU',
    );
    await view.rerender({
      snapshot: {
        ...start.snapshot,
        runtime: {
          ...start.snapshot.runtime,
          autopilot: plan({ plan_id: 'p2', check: 'checking' }),
        },
      },
    });
    expect(screen.queryByText(/A job is running/)).toBeNull();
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

  it('Dismiss sits in the button row before Preview and Use (GUI check 18 Dec, item 6)', async () => {
    const user = userEvent.setup();
    const dismiss = vi.fn();
    const view = render(SuggestionRows, { ...props(plan(found)), card: true, dismiss });
    (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
      'a',
    );
    await screen.findByRole('button', { name: 'Use' });
    const head = document.querySelector('.recipe-draft-head') as HTMLElement;
    expect(head.textContent?.trim()).toBe('Custom recipe');
    expect(head.querySelector('button')).toBeNull();
    const row = document.querySelector('.suggestion-buttons') as HTMLElement;
    const buttons = Array.from(row.querySelectorAll('button')).map((b) => b.textContent?.trim());
    expect(buttons[0]).toBe('Dismiss');
    expect(buttons.at(-1)).toBe('Use');
    await user.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(dismiss).toHaveBeenCalledOnce();
  });

  it('the ? behind Found lists the evidence', () => {
    render(SuggestionRows, props(plan({ ...found, regions: Array(9).fill({}) as never })));
    const tip = document.querySelector('.help-tip-text') as HTMLElement;
    expect(tip.textContent).toContain('ISO 6400 in the file.');
  });

  it('a refused Use says it was not used, under Suggested, and leaves the plan on screen', async () => {
    const user = userEvent.setup();
    const start = props(plan(found));
    start.use.mockRejectedValue(new Error('The photo or the settings changed.'));
    render(SuggestionRows, start);
    await user.click(screen.getByRole('button', { name: 'Use' }));
    const line = await screen.findByText('Not used: the photo or the settings changed.');
    expect(line.closest('[role="status"]')).toBeTruthy();
    expect(screen.queryByText(/Check again/)).toBeNull();
    // No link: the row recomputes by itself.
    expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
    // Under the Suggested block, next to the button that was pressed.
    const suggested = screen.getByText('Suggested').closest('.panel-row') as HTMLElement;
    expect(suggested.compareDocumentPosition(line) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Use' })).toBeTruthy();
  });

  it('a Use that failed otherwise says so with Try again, and the technical message in the title', async () => {
    const user = userEvent.setup();
    const start = props(plan(found));
    start.use.mockRejectedValueOnce(new Error('The settings file is locked.'));
    render(SuggestionRows, start);
    await user.click(screen.getByRole('button', { name: 'Use' }));
    const line = await screen.findByText('Could not use the suggestion.');
    expect(line.getAttribute('title')).toBe('The settings file is locked.');
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(start.use).toHaveBeenCalledTimes(2);
    expect(start.use).toHaveBeenLastCalledWith('p1');
    expect(screen.queryByText('Could not use the suggestion.')).toBeNull();
  });

  describe('Preview in Suggested (W3.9)', () => {
    it('Preview is drawn only for a suggestion and only where the preview is offered', () => {
      render(SuggestionRows, { ...props(plan(found)), previewOffered: false });
      expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull();
      cleanup();

      render(SuggestionRows, {
        ...props(plan({ ...found, state: 'matches' })),
        previewOffered: true,
      });
      expect(screen.queryByRole('button', { name: 'Preview' })).toBeNull();
      cleanup();

      render(SuggestionRows, { ...props(plan(found)), previewOffered: true });
      const button = screen.getByRole('button', { name: 'Preview' }) as HTMLButtonElement;
      expect(button.getAttribute('title')).toBe(
        'Shows the photo with and without the suggested fix, side by side in the preview',
      );
      expect(button.getAttribute('aria-pressed')).toBe('false');
      // Left of Use.
      const use = screen.getByRole('button', { name: 'Use' });
      expect(button.compareDocumentPosition(use) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
      const tip = document.querySelector('.help-tip-text') as HTMLElement;
      expect(tip.textContent).toContain('Preview shows a square of the photo with and without it.');
    });

    it('Preview is disabled while the queue is locked, with its reason, and pressed while open', async () => {
      const user = userEvent.setup();
      const preview = vi.fn();
      const view = render(SuggestionRows, {
        ...props(plan(found)),
        previewOffered: true,
        locked: true,
        lockedTitle: 'Finish or cancel the run to change settings.',
        preview,
      });
      const button = screen.getByRole('button', { name: 'Preview' }) as HTMLButtonElement;
      expect(button.disabled).toBe(true);
      expect(button.title).toBe('Available when the job finishes.');

      await view.rerender({ locked: false, previewing: true });
      expect(button.disabled).toBe(false);
      expect(button.getAttribute('aria-pressed')).toBe('true');
      await user.click(button);
      expect(preview).toHaveBeenCalledOnce();
    });
  });

  it('an Undo that failed says so with Try again', async () => {
    const user = userEvent.setup();
    const start = props(
      plan({
        ...found,
        state: 'matches',
        applied: { media_id: 'a', plan_id: 'p0', fields: { fix: 'noise', model_id: 'm' } },
      }),
    );
    start.undo.mockRejectedValueOnce(new Error('Nothing to put back.'));
    render(SuggestionRows, start);
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByText('Could not undo.')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    expect(start.undo).toHaveBeenCalledTimes(2);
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

  describe("the check's model", () => {
    const missingPlan = (fields: Partial<AutopilotPlan> = {}) =>
      plan({
        check: 'model_missing',
        reason: { code: 'model_missing', args: { model_id: 'localsr_diagnosis_v1' } },
        download_bytes: 9_000_000,
        ...fields,
      });
    const status = (fields: Partial<ModelDownloadStatus>): Map<string, ModelDownloadStatus> =>
      new Map([
        [
          'localsr_diagnosis_v1',
          {
            model_id: 'localsr_diagnosis_v1',
            status: 'downloading',
            progress: 0,
            ...fields,
          } as ModelDownloadStatus,
        ],
      ]);

    it('is offered as a download, never a check', async () => {
      const user = userEvent.setup();
      const start = props(missingPlan());
      render(SuggestionRows, start);
      await user.click(screen.getByRole('button', { name: /Check this photo · .* download/ }));
      expect(start.download).toHaveBeenCalledExactlyOnceWith('localsr_diagnosis_v1');
      expect(start.check).not.toHaveBeenCalled();
    });

    it('shows the queue, the percent with Cancel, and verifying', async () => {
      const user = userEvent.setup();
      const start = props(missingPlan());
      const view = render(SuggestionRows, { ...start, downloads: status({ status: 'queued' }) });
      expect(screen.getByText('Waiting to download…')).toBeTruthy();
      await user.click(screen.getByRole('button', { name: 'Cancel' }));
      expect(start.cancelDownload).toHaveBeenCalledExactlyOnceWith('localsr_diagnosis_v1');
      await view.rerender({ downloads: status({ progress: 41.6 }) });
      expect(screen.getByText('Downloading the check model… 42%')).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Cancel' })).toBeTruthy();
      await view.rerender({ downloads: status({ progress: 100, phase: 'verifying' }) });
      expect(screen.getByText('Verifying…')).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Cancel' })).toBeNull();
    });

    it('a failed download says so, keeps its message in the title, and Try again asks once more', async () => {
      const user = userEvent.setup();
      const start = props(missingPlan());
      render(SuggestionRows, {
        ...start,
        downloadFailures: {
          localsr_diagnosis_v1: {
            modelId: 'localsr_diagnosis_v1',
            name: 'Photo check',
            reason: 'server',
            done: 0,
            total: 9_000_000,
            message: 'HTTP 503',
          },
        },
      });
      const line = screen.getByText('Could not download the check model.');
      expect(line.getAttribute('title')).toBe(
        'The model server did not deliver this model. Try again later.',
      );
      await user.click(screen.getByRole('button', { name: 'Try again' }));
      expect(start.download).toHaveBeenCalledExactlyOnceWith('localsr_diagnosis_v1');
    });

    it('once it has arrived, the photo is checked without a second click', async () => {
      const user = userEvent.setup();
      const start = props(missingPlan());
      let arrived: () => void = () => {};
      start.download.mockImplementation(() => new Promise<void>((resolve) => (arrived = resolve)));
      const view = render(SuggestionRows, start);
      await user.click(screen.getByRole('button', { name: /Check this photo · .* download/ }));
      expect(screen.getByText('Waiting to download…')).toBeTruthy();
      await view.rerender({ downloads: status({ progress: 40 }) });
      expect(screen.getByText('Downloading the check model… 40%')).toBeTruthy();
      // The model landed: the host's plan now says not checked.
      await view.rerender({
        downloads: new Map(),
        snapshot: {
          ...start.snapshot,
          runtime: {
            ...start.snapshot.runtime,
            autopilot: plan({ plan_id: 'p2', check: 'not_checked' }),
          },
        },
      });
      expect(screen.getByText('Checking this photo…')).toBeTruthy();
      expect(screen.queryByRole('button', { name: 'Check this photo' })).toBeNull();
      arrived();
      await waitFor(() => expect(start.check).toHaveBeenCalledExactlyOnceWith('a'));
      expect(screen.queryByRole('button', { name: 'Check this photo' })).toBeNull();
    });

    it('waits for a click when a job has started meanwhile, or the download was cancelled', async () => {
      const user = userEvent.setup();
      const start = props(missingPlan());
      let arrived: () => void = () => {};
      start.download.mockImplementation(() => new Promise<void>((resolve) => (arrived = resolve)));
      const view = render(SuggestionRows, start);
      await user.click(screen.getByRole('button', { name: /Check this photo · .* download/ }));
      await view.rerender({
        locked: true,
        snapshot: {
          ...start.snapshot,
          runtime: {
            ...start.snapshot.runtime,
            autopilot: plan({ plan_id: 'p2', check: 'not_checked' }),
          },
        },
      });
      arrived();
      await waitFor(() =>
        expect(screen.getByRole('button', { name: 'Check this photo' })).toBeTruthy(),
      );
      expect(start.check).not.toHaveBeenCalled();
    });

    it('does not repeat the host sentence when a check is asked while the model is missing', async () => {
      const user = userEvent.setup();
      const start = props(plan());
      start.check.mockRejectedValue(new Error("Download the photo check's model first."));
      render(SuggestionRows, start);
      await user.click(screen.getByRole('button', { name: 'Check this photo' }));
      await waitFor(() => expect(start.check).toHaveBeenCalled());
      expect(screen.queryByText(/Download the photo check/)).toBeNull();
    });
  });

  describe('Suggest card fallbacks', () => {
    it('offers a 1-click Switch to Per frame & suggest button when Redraw is selected', async () => {
      const user = userEvent.setup();
      const onMakePhotoPreset = vi.fn();
      const start = props(
        plan({
          check: 'not_offered',
          reason: { code: 'main_model', args: { model_id: 'flashvsr_v11' } },
        }),
        { task: 'video' },
      );
      start.selectedMedia = { ...start.selectedMedia, kind: 'video' } as MediaItem;
      const view = render(SuggestionRows, { ...start, card: true, onMakePhotoPreset });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      expect(await screen.findByText(/Redraw enhances the whole clip on its own/)).toBeTruthy();
      const btn = screen.getByRole('button', { name: 'Switch to Per frame & suggest' });
      await user.click(btn);
      expect(onMakePhotoPreset).toHaveBeenCalledOnce();

      await view.rerender({
        snapshot: {
          ...start.snapshot,
          runtime: {
            ...start.snapshot.runtime,
            autopilot: plan({ plan_id: 'p2', check: 'not_checked' }),
          },
        },
      });
      await waitFor(() => expect(start.check).toHaveBeenCalledExactlyOnceWith('a'));
    });

    it('shows the new reason, not an endless check, when the switch leaves it not offered', async () => {
      const user = userEvent.setup();
      const onMakePhotoPreset = vi.fn();
      const start = props(
        plan({
          check: 'not_offered',
          reason: { code: 'main_model', args: { model_id: 'custom' } },
        }),
      );
      const view = render(SuggestionRows, { ...start, card: true, onMakePhotoPreset });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      expect(
        await screen.findByText("Suggestions need one of LocalSR's models as the upscaler."),
      ).toBeTruthy();
      await user.click(await screen.findByRole('button', { name: 'Switch to Best & suggest' }));
      expect(onMakePhotoPreset).toHaveBeenCalledOnce();
      expect(screen.getByText(/Checking photo for issues/)).toBeTruthy();
      // A wait can always be closed.
      expect(screen.getByRole('button', { name: 'Close' })).toBeTruthy();

      await view.rerender({
        snapshot: {
          ...start.snapshot,
          runtime: {
            ...start.snapshot.runtime,
            autopilot: plan({
              plan_id: 'p2',
              check: 'not_offered',
              reason: { code: 'size', args: { scale: 3 } },
            }),
          },
        },
      });
      expect(await screen.findByText(/Size is 3×/)).toBeTruthy();
      expect(screen.queryByText(/Checking photo for issues/)).toBeNull();
      expect(start.check).not.toHaveBeenCalled();
    });

    it('renders Looks clean when the check finds no issues', async () => {
      const start = props(
        plan({
          check: 'checked',
          findings: [],
          state: 'none',
          reason: { code: 'no_confident_finding', args: {} },
        }),
      );
      const view = render(SuggestionRows, { ...start, card: true });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      expect(await screen.findByText('Looks clean')).toBeTruthy();
      expect(screen.getByText(/No noise, blur or compression issues detected/)).toBeTruthy();
    });
  });

  describe('Look control (W7) and More detail alternative (W4)', () => {
    const estimate = (seconds: number, source: 'probe' | 'anchor' | 'catalog' = 'anchor') => ({
      seconds,
      low: seconds,
      high: seconds,
      source,
      measured_at: null,
      parts: [],
    });
    const quickerAlt = {
      kind: 'quicker',
      plan_id: 'q1',
      change: found.change!,
      estimate: estimate(120, 'probe'),
      main_estimate: estimate(540, 'probe'),
      saved_seconds: 420,
      download_bytes: 0,
      sets_preset: 'quick',
      notes: [],
    };
    const moreDetailAlt = {
      kind: 'more_detail',
      plan_id: 'md1',
      change: {
        fix: '',
        model_id: '',
        strength: 1,
        upscaler_model_id: 'kandinsky_imagesr_2_q8',
      },
      estimate: estimate(840, 'anchor'),
      main_estimate: estimate(540, 'probe'),
      saved_seconds: -300,
      download_bytes: 4_400_000_000,
      generative: { model_id: 'kandinsky_imagesr_2_q8', creativity: 'faithful' as const },
      notes: [],
    };

    it('Look is Natural by default, saves More detail, shows Updating… and announces result', async () => {
      const user = userEvent.setup();
      const updateSettings = vi.fn();
      const start = props(
        plan({ ...found, look_available: true, estimate: estimate(180, 'probe') }),
      );
      const view = render(SuggestionRows, { ...start, card: true, updateSettings });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      const group = await screen.findByRole('radiogroup', { name: 'Look' });
      const natural = screen.getByRole('radio', { name: 'Natural' });
      const moreDetail = screen.getByRole('radio', { name: 'More detail' });
      expect(natural.getAttribute('aria-checked')).toBe('true');
      expect(moreDetail.getAttribute('aria-checked')).toBe('false');
      expect(group).toBeTruthy();

      await user.click(moreDetail);
      expect(updateSettings).toHaveBeenCalledExactlyOnceWith({ suggest_look: 'more_detail' });
      expect(await screen.findByText('Updating…')).toBeTruthy();

      const updated = props(
        plan({
          ...found,
          plan_id: 'p2',
          look_available: true,
          estimate: estimate(180, 'probe'),
          alternatives: [moreDetailAlt],
        }),
        { suggest_look: 'more_detail' },
      );
      await view.rerender({ ...updated, card: true, updateSettings });
      expect(screen.queryByText('Updating…')).toBeNull();
      expect(screen.getByText('Look: More detail. The suggestion was updated.')).toBeTruthy();

      await user.click(screen.getByRole('radio', { name: 'Natural' }));
      expect(updateSettings).toHaveBeenLastCalledWith({ suggest_look: 'natural' });
      const unchanged = props(
        plan({
          ...found,
          plan_id: 'p3',
          look_available: true,
          estimate: estimate(180, 'probe'),
          alternatives: [moreDetailAlt],
        }),
        { suggest_look: 'natural' },
      );
      await view.rerender({ ...unchanged, card: true, updateSettings });
      expect(screen.getByText('Look: Natural. The suggestion is the same.')).toBeTruthy();
    });

    it('arrow keys change Look between Natural and More detail', async () => {
      const user = userEvent.setup();
      const updateSettings = vi.fn();
      const start = props(plan({ ...found, look_available: true }));
      const view = render(SuggestionRows, { ...start, card: true, updateSettings });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      const natural = await screen.findByRole('radio', { name: 'Natural' });
      natural.focus();
      await user.keyboard('{ArrowRight}');
      expect(updateSettings).toHaveBeenCalledExactlyOnceWith({ suggest_look: 'more_detail' });
    });

    it('hides Look for video, unchecked photo, absent look_available, and look_available false', async () => {
      const hiddenCases: Array<{
        label: string;
        planFields: Partial<AutopilotPlan>;
        isVideo?: boolean;
      }> = [
        { label: 'old host (absent)', planFields: { ...found } },
        { label: 'measured-no-rule (false)', planFields: { ...found, look_available: false } },
        { label: 'unchecked', planFields: { check: 'not_checked', look_available: true } },
        { label: 'video', planFields: { ...found, look_available: true }, isVideo: true },
      ];
      for (const item of hiddenCases) {
        const start = props(plan(item.planFields), item.isVideo ? { task: 'video' } : undefined);
        if (item.isVideo)
          start.selectedMedia = { ...start.selectedMedia, kind: 'video' } as MediaItem;
        const view = render(SuggestionRows, { ...start, card: true });
        (
          view.component as unknown as { triggerAutoRecipe: (id?: string) => void }
        ).triggerAutoRecipe('a');
        expect(screen.queryByRole('radiogroup', { name: 'Look' }), item.label).toBeNull();
        cleanup();
      }
    });

    it('shows Quick sentence in Look tip only at Quick, and shows over-20-minute tip in the right HelpTip', async () => {
      const slowEstimate = estimate(42 * 60, 'anchor');
      const quickStart = props(
        plan({ ...found, look_available: true, more_detail_too_slow: slowEstimate }),
        { quality: 'quick', suggest_look: 'more_detail' },
      );
      const quickView = render(SuggestionRows, { ...quickStart, card: true, qualityName: 'Quick' });
      (
        quickView.component as unknown as { triggerAutoRecipe: (id?: string) => void }
      ).triggerAutoRecipe('a');
      const quickLookTip = document.querySelector('#help-look') as HTMLElement;
      expect(quickLookTip.textContent).toContain(
        'Plans that redraw detail are offered with Preset on Best.',
      );
      expect(quickLookTip.textContent).toContain(
        'A plan with more detail would take about 42 min here, so it is not offered.',
      );
      cleanup();

      const bestWithQuicker = props(
        plan({
          ...found,
          look_available: true,
          more_detail_too_slow: slowEstimate,
          alternatives: [quickerAlt],
        }),
        { quality: 'best', suggest_look: 'more_detail' },
      );
      const bestView = render(SuggestionRows, { ...bestWithQuicker, card: true });
      (
        bestView.component as unknown as { triggerAutoRecipe: (id?: string) => void }
      ).triggerAutoRecipe('a');
      const bestLookTip = document.querySelector('#help-look') as HTMLElement;
      const insteadTip = document.querySelector('#help-instead') as HTMLElement;
      expect(bestLookTip.textContent).not.toContain('offered with Preset on Best');
      expect(bestLookTip.textContent).not.toContain('about 42 min');
      expect(insteadTip.textContent).toContain(
        'A plan with more detail would take about 42 min here, so it is not offered.',
      );
    });

    it('renders Quicker and More detail independently with Labs pill, Fable warning, Use, applied card, and Undo', async () => {
      const user = userEvent.setup();
      const preview = vi.fn();
      const start = props(
        plan({
          ...found,
          look_available: true,
          alternatives: [quickerAlt, moreDetailAlt],
        }),
        { quality: 'best', suggest_look: 'more_detail' },
      );
      const view = render(SuggestionRows, {
        ...start,
        card: true,
        previewOffered: true,
        preview,
      });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );

      expect(
        await screen.findByText(/More detail · about 14 min · estimate · 4\.4 GB download/),
      ).toBeTruthy();
      expect(screen.getByText('Labs').classList.contains('pill')).toBe(true);
      const warning = screen.getByText(
        /Kandinsky ImageSR 2\.0 Q8 redraws fine detail\. It is not recovered from the photo\./,
      );
      expect(warning).toBeTruthy();

      const useMoreDetail = screen.getByRole('button', { name: 'Use the plan with more detail' });
      expect(useMoreDetail.getAttribute('aria-describedby')).toBe(warning.id);
      expect(useMoreDetail.getAttribute('title')).toBe(
        "Uses Kandinsky ImageSR 2.0 Q8 for the upscale. Fine texture will be new, not the photo's own. Undo brings your settings back. Changes the settings of every photo. Choose This photo above to change only this one.",
      );
      expect(start.download).not.toHaveBeenCalled();

      await user.click(screen.getByRole('button', { name: 'Preview the plan with more detail' }));
      expect(preview).toHaveBeenCalledWith(expect.objectContaining({ plan_id: 'md1' }));

      await user.click(useMoreDetail);
      expect(start.use).toHaveBeenCalledExactlyOnceWith('md1');
      expect(start.download).not.toHaveBeenCalled();

      const applied = props(
        plan({
          ...found,
          state: 'matches',
          look_available: false,
          applied: { media_id: 'a', plan_id: 'md1', kind: 'more_detail', fields: {} },
        }),
      );
      await view.rerender({ ...applied, card: true });
      expect(await screen.findByText('In use')).toBeTruthy();
      expect(screen.getByText('More detail in use · redraws fine detail')).toBeTruthy();
      await user.click(screen.getByRole('button', { name: 'Undo' }));
      expect(applied.undo).toHaveBeenCalledOnce();
    });

    it('reports CHANGED refusal and disabled reasons when locked', async () => {
      const user = userEvent.setup();
      const start = props(
        plan({
          ...found,
          look_available: true,
          alternatives: [moreDetailAlt],
        }),
        { quality: 'best', suggest_look: 'more_detail' },
      );
      start.use.mockRejectedValueOnce(new Error('The photo or the settings changed.'));
      const view = render(SuggestionRows, {
        ...start,
        card: true,
        previewOffered: true,
      });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      await user.click(
        await screen.findByRole('button', { name: 'Use the plan with more detail' }),
      );
      expect(await screen.findByText('Not used: the photo or the settings changed.')).toBeTruthy();

      await view.rerender({
        ...start,
        card: true,
        previewOffered: true,
        locked: true,
        lockedTitle: 'Finish or cancel the run to change settings.',
      });
      expect(
        (screen.getByRole('radio', { name: 'More detail' }) as HTMLButtonElement).disabled,
      ).toBe(true);
      expect(
        (screen.getByRole('button', { name: 'Use the plan with more detail' }) as HTMLButtonElement)
          .title,
      ).toBe('Finish or cancel the run to change settings.');
      expect(
        (
          screen.getByRole('button', {
            name: 'Preview the plan with more detail',
          }) as HTMLButtonElement
        ).title,
      ).toBe('Available when the job finishes.');
    });

    it('shows Look in matches, nothing_at_quality and none when look_available is true, and renders at most two Instead rows', async () => {
      for (const state of ['matches', 'nothing_at_quality', 'none'] as const) {
        const start = props(
          plan({
            ...found,
            state,
            change: state === 'matches' ? found.change : undefined,
            reason:
              state === 'none'
                ? { code: 'no_confident_finding', args: {} }
                : state === 'nothing_at_quality'
                  ? { code: 'no_extra_fix', args: { why: 'time', best_would: 'noise' } }
                  : found.reason!,
            look_available: true,
            alternatives: [
              quickerAlt,
              moreDetailAlt,
              { ...moreDetailAlt, plan_id: 'md2' },
              { ...quickerAlt, plan_id: 'q2' },
            ],
          }),
        );
        const view = render(SuggestionRows, { ...start, card: true });
        (
          view.component as unknown as { triggerAutoRecipe: (id?: string) => void }
        ).triggerAutoRecipe('a');
        expect(await screen.findByRole('radiogroup', { name: 'Look' }), state).toBeTruthy();
        if (state === 'matches') {
          expect(screen.getAllByRole('button', { name: /^Use the / })).toHaveLength(2);
        } else {
          expect(screen.queryByText('Instead')).toBeNull();
        }
        cleanup();
      }
    });
  });

  describe('W-11 Also possible offers', () => {
    it('Add moves an offer into the suggestion and Use sends it', async () => {
      const user = userEvent.setup();
      const suggestionCost = vi.fn().mockResolvedValue({
        added_cost: 95,
        download_bytes: 600_000_000,
        estimate: {
          seconds: 210,
          low: 190,
          high: 230,
          source: 'job',
          measured_at: null,
          parts: [],
        },
      });
      const start = props(
        plan({
          ...found,
          estimate: {
            seconds: 180,
            low: 160,
            high: 200,
            source: 'job',
            measured_at: null,
            parts: [],
          },
          download_bytes: 464_000_000,
          offers: [
            { step: 'colour', code: 'monochrome', args: {} },
            { step: 'repair', code: 'marks_found', args: { count: 14 } },
          ],
        }),
      );
      start.snapshot.engine = {
        ...start.snapshot.engine!,
        features: [...(start.snapshot.engine?.features ?? []), 'image_repair'],
      };
      const view = render(SuggestionRows, { ...start, card: true, suggestionCost });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      expect(await screen.findByText('Also possible')).toBeTruthy();
      expect(screen.getByText('Colour · black-and-white photo')).toBeTruthy();
      expect(screen.getByText('Dust & scratches · 14 marks')).toBeTruthy();

      await user.click(screen.getByRole('button', { name: 'Add Colour' }));
      expect(screen.queryByText('Colour · black-and-white photo')).toBeNull();
      expect(screen.getByText('+ Colour')).toBeTruthy();
      expect(screen.getByRole('button', { name: 'Remove Colour' })).toBeTruthy();
      await waitFor(() => expect(suggestionCost).toHaveBeenCalledWith('p1', ['colour']));

      await user.click(screen.getByRole('button', { name: 'Use' }));
      await waitFor(() => expect(start.use).toHaveBeenCalledWith('p1', ['colour']));
    });

    it('a clean photo with an offer can still be used after Add', async () => {
      const user = userEvent.setup();
      const start = props(
        plan({
          check: 'checked',
          state: 'none',
          findings: [],
          reason: { code: 'no_confident_finding', args: {} },
          offers: [{ step: 'colour', code: 'monochrome', args: {} }],
        }),
      );
      const view = render(SuggestionRows, { ...start, card: true });
      (view.component as unknown as { triggerAutoRecipe: (id?: string) => void }).triggerAutoRecipe(
        'a',
      );
      expect(await screen.findByText('Looks clean')).toBeTruthy();
      expect(screen.getByText('Also possible')).toBeTruthy();
      const useBtn = screen.getByRole('button', { name: 'Use' }) as HTMLButtonElement;
      expect(useBtn.disabled).toBe(true);

      await user.click(screen.getByRole('button', { name: 'Add Colour' }));
      expect(useBtn.disabled).toBe(false);

      await user.click(useBtn);
      await waitFor(() => expect(start.use).toHaveBeenCalledWith('p1', ['colour']));
    });
  });
});
