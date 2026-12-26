// @vitest-environment jsdom
import { cleanup, fireEvent, render } from '@testing-library/svelte';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import MediaQueue from './MediaQueue.svelte';
import type { JobRecord, MediaItem } from './lib/types';
import { setLocalePreference } from './lib/i18n';

// The real action, with its updates counted: an update means the row was gone through again.
const thumbnailUpdates = vi.hoisted(() => ({ count: 0 }));
vi.mock('./lib/needThumbnail', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/needThumbnail')>();
  return {
    needThumbnail: (...args: Parameters<typeof actual.needThumbnail>) => {
      const action = actual.needThumbnail(...args);
      return {
        ...action,
        update(next: Parameters<typeof actual.needThumbnail>[1]) {
          thumbnailUpdates.count += 1;
          action.update(next);
        },
      };
    },
  };
});

const media = (n: number): MediaItem => ({
  id: `p${n}`,
  path: `/p${n}.jpg`,
  name: `p${n}.jpg`,
  kind: 'image',
  width: 1000,
  height: 800,
  frame_count: 1,
  fps: 0,
  duration_seconds: 0,
  preview_data_url: '',
  probe_status: 'ready',
  error: '',
  selected: n === 1,
});
const job = (n: number, extra: Partial<JobRecord> = {}): JobRecord => ({
  id: `j${n}`,
  media_id: `p${n}`,
  media_name: `p${n}.jpg`,
  media_kind: 'image',
  status: 'queued',
  progress: 0,
  output_path: '',
  error: '',
  created_at: 1000 + n,
  model_label: 'SPAN ×4',
  ...extra,
});

function props(jobs: JobRecord[], count = 4) {
  return {
    groups: [],
    picks: [],
    togglePick: () => undefined,
    clearPicks: () => undefined,
    clearOutputs: () => undefined,
    showResult: () => undefined,
    openCompare: () => undefined,
    compareActive: false,
    items: Array.from({ length: count }, (_, i) => media(i + 1)),
    jobs,
    activeJobId: jobs.find((j) => j.status === 'running')?.id ?? '',
    scopeWarning: false,
    scopeHint: '',
    benchmarkRunning: false,
    inflightMediaIds: new Set(
      jobs
        .filter((j) => ['queued', 'running', 'starting'].includes(j.status))
        .map((j) => j.media_id),
    ),
    addFiles: async () => undefined,
    selectQueueMedia: async () => undefined,
    addFolder: async () => undefined,
    removeMedia: async () => undefined,
    clearMedia: () => undefined,
  };
}

const row = (container: HTMLElement, n: number) =>
  container.querySelectorAll<HTMLElement>('.media-row')[n - 1];

let scrolled: HTMLElement[] = [];
beforeEach(() => {
  scrolled = [];
  vi.useFakeTimers();
  vi.setSystemTime(100_000);
  Element.prototype.scrollIntoView = function (this: HTMLElement) {
    scrolled.push(this);
  };
});
afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('Inputs list while a batch runs', () => {
  it('draws a progress line for the running row only, with its value and file name', () => {
    const jobs = [
      job(1, { status: 'completed', progress: 100, elapsed_seconds: 31 }),
      job(2, { status: 'running', progress: 38 }),
      job(3),
      job(4, { status: 'failed', error: 'boom' }),
    ];
    const { container } = render(MediaQueue, props(jobs));
    const bars = container.querySelectorAll('[role="progressbar"]');
    expect(bars).toHaveLength(1);
    const bar = bars[0];
    expect(row(container, 2).contains(bar)).toBe(true);
    expect(bar.getAttribute('aria-valuenow')).toBe('38');
    expect(bar.getAttribute('aria-valuemin')).toBe('0');
    expect(bar.getAttribute('aria-valuemax')).toBe('100');
    expect(bar.getAttribute('aria-label')).toBe('Progress of p2.jpg');
    expect((bar.firstElementChild as HTMLElement).style.transform).toBe('scaleX(0.38)');
    expect(row(container, 2).classList.contains('running')).toBe(true);
    expect(row(container, 3).classList.contains('running')).toBe(false);
    const text = (n: number) => row(container, n).querySelector('.queue-state');
    expect(text(2)?.textContent).toBe('Running · 38%');
    expect(text(2)?.getAttribute('title')).toBe('Running SPAN ×4');
    expect(text(3)?.textContent).toBe('Waiting · 1 of 1');
    expect(text(1)?.textContent).toBe('Done · 31 s');
    expect(text(4)?.textContent).toBe('Failed');
    expect(text(4)?.querySelector('svg')).toBeTruthy();
    expect(text(4)?.getAttribute('title')).toBe('boom');
  });

  it('marks both rows of two lanes, each with its own value', () => {
    const jobs = [
      job(1, { status: 'running', progress: 38 }),
      job(2, { status: 'running', progress: 71 }),
    ];
    const { container } = render(MediaQueue, props(jobs, 2));
    const values = [...container.querySelectorAll('[role="progressbar"]')].map((bar) =>
      bar.getAttribute('aria-valuenow'),
    );
    expect(values).toEqual(['38', '71']);
  });

  it('shows a travelling segment, not a number, while the progress is not known', () => {
    const { container } = render(MediaQueue, props([job(1, { status: 'starting' })], 1));
    const bar = container.querySelector('[role="progressbar"]')!;
    expect(bar.hasAttribute('aria-valuenow')).toBe(false);
    expect(bar.classList.contains('indeterminate')).toBe(true);
  });

  it('keeps Clear unavailable with its reason while a queue runs', async () => {
    const { container } = render(MediaQueue, props([job(1, { status: 'running' })]));
    const more = container.querySelector<HTMLButtonElement>('.media-actions .more-trigger')!;
    await fireEvent.click(more);
    const clear = container.querySelector<HTMLButtonElement>('.media-actions [role="menuitem"]')!;
    expect(clear.textContent?.trim()).toBe('Clear');
    expect(clear.disabled).toBe(true);
    expect(clear.getAttribute('title')).toBe('Cannot clear the list while a queue runs.');
  });
});

describe('row styles', () => {
  it('has a plain line on a running row: no sheen', () => {
    const { container } = render(MediaQueue, props([job(1, { status: 'running' })], 1));
    expect(container.querySelector('[role="progressbar"]')).not.toBeNull();
    expect(container.querySelector('.sheen')).toBeNull();
  });

  it('decodes queue thumbnails asynchronously at an explicit size, never lazily', () => {
    const item = { ...media(1), preview_data_url: 'data:image/jpeg;base64,thumb' };
    const { container } = render(MediaQueue, { ...props([], 1), items: [item] });
    const img = container.querySelector('.thumb img');
    expect(img?.getAttribute('decoding')).toBe('async');
    // Lazy loading never loads a thumbnail in a hidden list, so decode() would wait forever.
    expect(img?.hasAttribute('loading')).toBe(false);
    expect(img?.getAttribute('width')).toBe('44');
    expect(img?.getAttribute('height')).toBe('44');
  });

  it('renders thumbnails from file-backed asset URLs as well as legacy data URLs', () => {
    const url = 'asset://localhost/%2Fcache%2Fpreviews%2Fabc123.jpg';
    const item = { ...media(1), preview_data_url: url };
    const { container } = render(MediaQueue, { ...props([], 1), items: [item] });
    const img = container.querySelector('.thumb img');
    expect(img?.getAttribute('src')).toBe(url);
  });

  it('updates the active row from live activeProgress and activeJobSteps without changing jobs', async () => {
    const staleJobs = [job(1, { status: 'running', progress: 12 }), job(2)];
    const steps = [
      {
        kind: 'stabilise',
        fix: '',
        model_id: '',
        state: 'done' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'upscale',
        fix: '',
        model_id: 'span_photo_x4',
        state: 'running' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'sharpen',
        fix: '',
        model_id: '',
        state: 'waiting' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
    ];
    const view = render(MediaQueue, {
      ...props(staleJobs, 2),
      activeProgress: 40,
      activeJobSteps: steps,
      stepNameSettings: { output_scale: 4, task: 'upscale' },
    });
    expect(row(view.container, 1).querySelector('.queue-state')?.textContent).toBe(
      'Step 2 of 3 · 40%',
    );
    expect(row(view.container, 1).querySelector('.queue-state')?.getAttribute('title')).toBe(
      'Step 2 of 3 · Upscale 4×',
    );
    expect(
      row(view.container, 1).querySelector('[role="progressbar"]')?.getAttribute('aria-valuenow'),
    ).toBe('40');
    await view.rerender({
      ...props(staleJobs, 2),
      activeProgress: 75,
      activeJobSteps: steps,
      stepNameSettings: { output_scale: 4, task: 'upscale' },
    });
    expect(row(view.container, 1).querySelector('.queue-state')?.textContent).toBe(
      'Step 2 of 3 · 75%',
    );
  });

  it('lets a progress tick go past the rows it does not change', async () => {
    // The window hands over its lists again on every change of its state, unchanged.
    const jobs = [job(1, { status: 'running', progress: 5 }), job(2), job(3)];
    const base = { ...props(jobs, 3), thumbnailsActive: true, requestThumbnail: () => undefined };
    const view = render(MediaQueue, { ...base, activeProgress: 10 });
    thumbnailUpdates.count = 0;
    for (const progress of [20, 30, 40]) {
      await view.rerender({
        ...base,
        activeProgress: progress,
        inflightMediaIds: new Set(base.inflightMediaIds),
      });
    }
    expect(row(view.container, 1).querySelector('.queue-state')?.textContent).toBe('Running · 40%');
    expect(thumbnailUpdates.count).toBe(0);
    // A new list where one picture changed goes through that row only.
    const items = [...base.items];
    items[1] = { ...items[1], selected: true };
    await view.rerender({ ...base, items, activeProgress: 40 });
    expect(thumbnailUpdates.count).toBe(1);
    expect(row(view.container, 2).classList.contains('selected')).toBe(true);
  });

  it('shows Interrupted with a plain reason on a row whose job stopped when LocalSR closed', () => {
    const { container } = render(
      MediaQueue,
      props(
        [
          job(1, {
            status: 'interrupted',
            error: 'The desktop host stopped before the job finished.',
          }),
        ],
        1,
      ),
    );
    const state = row(container, 1).querySelector('.queue-state');
    expect(state?.textContent).toBe('Interrupted');
    expect(state?.classList.contains('failed')).toBe(false);
    expect(state?.getAttribute('title')).toBe('LocalSR closed before this job finished.');
  });

  it('shows Cancelled on a row whose latest job was cancelled', () => {
    const { container } = render(
      MediaQueue,
      props([job(1, { status: 'cancelled', error: 'Cancelled by the user.' })], 1),
    );
    const state = row(container, 1).querySelector('.queue-state');
    expect(state?.textContent).toBe('Cancelled');
    expect(state?.classList.contains('failed')).toBe(false);
    expect(state?.getAttribute('title')).toBe('Cancelled by the user.');
  });

  it('summarizes raw ffmpeg stderr to one plain sentence in the failed row tooltip', () => {
    const { container } = render(
      MediaQueue,
      props(
        [
          job(1, {
            status: 'failed',
            error:
              'External FFmpeg failed during external_encode: [libx265 @ 0x55a123] Cannot open encoder\nConversion failed!',
          }),
        ],
        1,
      ),
    );
    const state = row(container, 1).querySelector('.queue-state.failed');
    expect(state?.textContent).toBe('Failed');
    expect(state?.querySelector('svg')).toBeTruthy();
    expect(state?.getAttribute('title')).not.toContain('[libx265');
    expect(state?.getAttribute('title')).toBe(
      'FFmpeg could not encode the video; try another codec or format.',
    );
  });

  it('a file with its own settings has the dot', () => {
    const baseProps = props([], 2);
    const own = {
      quality: 'quick' as const,
      content: 'photo' as const,
      fixes: [],
      preset_pins: {},
      selected_model_id: 'localsr_quick_x4_v1',
      selected_video_model_id: 'frame_by_frame',
      fix_stages: [],
      step_stages: [],
      output_scale: 2,
      target_size: null,
    };
    const items = [
      { ...baseProps.items[0], name: 'Market.jpg', own_settings: own },
      { ...baseProps.items[1], name: 'Bridge.jpg', own_settings: null },
    ];
    const { container } = render(MediaQueue, { ...baseProps, items });
    const mark = row(container, 1).querySelector('.pick-mark');
    expect(mark).not.toBeNull();
    expect(mark?.getAttribute('title')).toBe('Has its own settings');
    expect(mark?.getAttribute('aria-label')).toBe('Has its own settings');
    expect(row(container, 1).querySelector('strong')?.textContent).toBe('Market.jpg');
    expect(row(container, 2).querySelector('.pick-mark')).toBeNull();
  });
});

describe('A long Inputs list', () => {
  // jsdom has no layout: every row is `rowPx` high (64 px unless a test scales it) and the
  // list shows 640 px. As in a browser, `offsetHeight` rounds the height.
  let rowPx = 64;
  beforeEach(() => {
    rowPx = 64;
    vi.spyOn(HTMLElement.prototype, 'offsetHeight', 'get').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.classList.contains('media-row') ? Math.round(rowPx) : 0;
    });
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: Element,
    ) {
      const height = this.classList.contains('media-row') ? rowPx : 0;
      return { x: 0, y: 0, top: 0, left: 0, right: 0, bottom: height, width: 0, height } as DOMRect;
    });
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.classList.contains('media-list') ? 640 : 0;
    });
  });
  afterEach(() => {
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  const list = (container: HTMLElement) => container.querySelector<HTMLElement>('.media-list')!;
  const names = (container: HTMLElement) =>
    [...container.querySelectorAll('.media-row strong')].map((name) => name.textContent);
  /** Heights of the empty blocks between the drawn rows, in order. */
  const blocks = (container: HTMLElement) =>
    [...list(container).querySelectorAll<HTMLElement>(':scope > .media-gap')].map((block) =>
      parseFloat(block.style.height),
    );
  /** The height of the drawn rows and the blocks together: that of the whole list. */
  const total = (container: HTMLElement, rowHeight = 64) =>
    blocks(container).reduce((sum, height) => sum + height, 0) +
    container.querySelectorAll('.media-row').length * rowHeight;
  const scrollTo = async (container: HTMLElement, top: number) => {
    list(container).scrollTop = top;
    await fireEvent.scroll(list(container));
    await vi.advanceTimersByTimeAsync(0);
  };

  it('draws the rows around the visible part and keeps the scroll height of all', async () => {
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    const drawn = view.container.querySelectorAll('.media-row');
    expect(drawn.length).toBeGreaterThan(10);
    expect(drawn.length).toBeLessThan(60);
    expect(names(view.container)[0]).toBe('p1.jpg');
    // The last row is drawn too, after a block for the rows between: Shift+Tab from below
    // the list lands on it, as with every row drawn.
    expect(names(view.container).at(-1)).toBe('p500.jpg');
    expect(drawn[0].getAttribute('aria-setsize')).toBe('500');
    expect(drawn[0].getAttribute('aria-posinset')).toBe('1');
    expect(blocks(view.container)).toHaveLength(1);
    // Drawn rows and blocks add up to 500 rows of 64 px.
    expect(total(view.container)).toBe(500 * 64);

    await scrollTo(view.container, 200 * 64);
    expect(names(view.container)).toContain('p201.jpg');
    expect(names(view.container)).not.toContain('p2.jpg');
    // So is the first: Tab from above the list lands on it.
    expect(names(view.container)[0]).toBe('p1.jpg');
    const second = row(view.container, 2);
    const index = Number(second.getAttribute('aria-posinset'));
    expect(second.querySelector('strong')?.textContent).toBe(`p${index}.jpg`);
    expect(blocks(view.container)[0]).toBe((index - 2) * 64);
    expect(total(view.container)).toBe(500 * 64);
  });

  it('keeps the row that holds the keyboard while the list scrolls away from it', async () => {
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    const select = row(view.container, 3).querySelector<HTMLButtonElement>('.media-select')!;
    // Reached with the keyboard, so the focus shows (`:focus-visible`).
    await fireEvent.keyDown(document.body, { key: 'Tab' });
    select.focus();
    await scrollTo(view.container, 300 * 64);
    expect(names(view.container)).toContain('p3.jpg');
    expect(names(view.container)).toContain('p301.jpg');
    expect(document.activeElement).toBe(select);
    select.blur();
    await vi.advanceTimersByTimeAsync(0);
    expect(names(view.container)).not.toContain('p3.jpg');
  });

  it('draws the row that holds the keyboard with its neighbours, not every row between', async () => {
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    const select = row(view.container, 3).querySelector<HTMLButtonElement>('.media-select')!;
    await fireEvent.keyDown(document.body, { key: 'Tab' });
    select.focus();
    await scrollTo(view.container, 300 * 64);
    const drawn = names(view.container);
    // Tab and Shift+Tab from it find the rows next to it (the first row is drawn anyway).
    expect(drawn.slice(0, 4)).toEqual(['p1.jpg', 'p2.jpg', 'p3.jpg', 'p4.jpg']);
    expect(row(view.container, 5).getAttribute('aria-posinset')).not.toBe('5');
    expect(drawn).toContain('p301.jpg');
    expect(drawn).not.toContain('p100.jpg');
    expect(drawn.length).toBeLessThan(80);
    expect(document.activeElement).toBe(select);
    // The blocks between keep every row in its place.
    expect(total(view.container)).toBe(500 * 64);
  });

  it('keeps a row focused by a click too, with its neighbours only', async () => {
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    const select = row(view.container, 3).querySelector<HTMLButtonElement>('.media-select')!;
    // A mouse press focuses the photo without showing the focus.
    await fireEvent.pointerDown(select);
    await fireEvent.mouseDown(select);
    select.focus();
    await scrollTo(view.container, 300 * 64);
    expect(names(view.container)).toContain('p3.jpg');
    expect(names(view.container)).not.toContain('p100.jpg');
    expect(view.container.querySelectorAll('.media-row').length).toBeLessThan(80);
    expect(document.activeElement).toBe(select);
  });

  it('adds up the rows by their exact height at an interface scale of 110 %', async () => {
    rowPx = 70.4;
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    expect(total(view.container, 70.4)).toBeCloseTo(500 * 70.4, 3);
  });

  it('measures the rows again when a new interface scale changes their height', async () => {
    const observers: ResizeObserverCallback[] = [];
    vi.stubGlobal(
      'ResizeObserver',
      class {
        constructor(callback: ResizeObserverCallback) {
          observers.push(callback);
        }
        observe() {}
        unobserve() {}
        disconnect() {}
      },
    );
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    rowPx = 70.4;
    for (const callback of observers) callback([], {} as ResizeObserver);
    await vi.advanceTimersByTimeAsync(0);
    expect(total(view.container, 70.4)).toBeCloseTo(500 * 70.4, 3);
  });

  it('draws the rows of a list that got shorter while it was scrolled far down', async () => {
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    await scrollTo(view.container, 30_000);
    await view.rerender(props([], 10));
    await vi.advanceTimersByTimeAsync(0);
    expect(names(view.container)).toHaveLength(10);
    expect(blocks(view.container)).toEqual([]);
  });

  it('brings a far input into view when asked to show it', async () => {
    const view = render(MediaQueue, props([], 500));
    await vi.advanceTimersByTimeAsync(0);
    scrolled = [];
    await (view.component as unknown as { showInput: (id: string) => Promise<void> }).showInput(
      'p420',
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(scrolled.map((element) => element.querySelector('strong')?.textContent)).toEqual([
      'p420.jpg',
    ]);
    expect(list(view.container).scrollTop).toBe(420 * 64 - 640);
  });
});

describe('Inputs list with jobs of several kinds (EQ-3)', () => {
  const lines = (container: HTMLElement, n: number) =>
    [...row(container, n).querySelectorAll('.queue-state')].map((line) => line.textContent);

  it('a waiting edit shows its state, the word Edit and the label', () => {
    const jobs = [
      job(1, { status: 'running', progress: 38 }),
      job(2, { kind: 'edit', label: 'Remove the cable on the left' }),
      job(3),
    ];
    const { container } = render(MediaQueue, props(jobs));
    expect(lines(container, 2)).toEqual(['Waiting · 1 of 2 · Edit "Remove the cable on the left"']);
    expect(row(container, 2).querySelector('.queue-state')?.getAttribute('title')).toContain(
      'Remove the cable on the left',
    );
    // A plain upscale queue shows no kind word.
    expect(lines(container, 3)).toEqual(['Waiting · 2 of 2']);
    expect(lines(container, 1)).toEqual(['Running · 38%']);
  });

  it('shows the label of the host as it is, with … only when the host cut it', () => {
    const cut = `${'x'.repeat(40)}…`;
    const jobs = [
      job(1, { status: 'running' }),
      job(2, { kind: 'edit', label: cut }),
      job(3, { kind: 'edit', label: 'x'.repeat(40) }),
    ];
    const { container } = render(MediaQueue, props(jobs));
    expect(lines(container, 2)).toEqual([`Waiting · 1 of 2 · Edit "${cut}"`]);
    expect(lines(container, 3)).toEqual([`Waiting · 2 of 2 · Edit "${'x'.repeat(40)}"`]);
  });

  it('a running edit reads Edit and the label on a single job, and adds % in a multi-file run', () => {
    const single = [job(1, { status: 'running', progress: 41, kind: 'edit', label: 'Warmer sky' })];
    const { container } = render(MediaQueue, props(single));
    expect(lines(container, 1)).toEqual(['Edit · "Warmer sky"']);
    cleanup();
    const multi = [
      job(1, { status: 'running', progress: 41, kind: 'edit', label: 'Warmer sky' }),
      job(2),
    ];
    const view = render(MediaQueue, props(multi));
    expect(lines(view.container, 1)).toEqual(['Edit · 41% · "Warmer sky"']);
  });

  it('a file with an upscale running and two edits waiting has three lines', () => {
    const jobs = [
      job(1, { id: 'a', status: 'running', progress: 38 }),
      { ...job(1, { id: 'b', kind: 'edit', label: 'First' }), created_at: 2000 },
      { ...job(1, { id: 'c', kind: 'edit', label: 'Second' }), created_at: 2001 },
    ];
    const { container } = render(MediaQueue, props(jobs));
    expect(lines(container, 1)).toEqual([
      'Running · 38%',
      'Waiting · 1 of 2 · Edit "First"',
      'Waiting · 2 of 2 · Edit "Second"',
    ]);
  });

  it('a row with several job lines keeps room under the last one, from tokens only', () => {
    const jobs = [
      job(1, { id: 'a', status: 'running', progress: 38 }),
      { ...job(1, { id: 'b', kind: 'edit', label: 'First' }), created_at: 2000 },
      job(2, { status: 'running' }),
    ];
    const { container } = render(MediaQueue, props(jobs));
    expect(row(container, 1).classList.contains('several')).toBe(true);
    expect(row(container, 2).classList.contains('several')).toBe(false);
    const css = readFileSync(join(process.cwd(), 'src/styles.css'), 'utf8');
    const rule = css.match(/\.media-row\.several\s*\{([^}]*)\}/);
    expect(rule?.[1]).toMatch(/padding-bottom:\s*var\(--space-\d\)/);
  });

  it('names an upscale or restore only when the file has another job', () => {
    const jobs = [
      job(1, { id: 'a', status: 'running' }),
      { ...job(1, { id: 'b', kind: 'upscale' }), created_at: 2000 },
      { ...job(1, { id: 'c', kind: 'restore' }), created_at: 2001 },
    ];
    const { container } = render(MediaQueue, props(jobs));
    expect(lines(container, 1)).toEqual([
      'Running · 0%'.replace(' · 0%', ''),
      'Waiting · 1 of 2 · Upscale',
      'Waiting · 2 of 2 · Restore',
    ]);
  });

  it('folds the jobs beyond four lines into one', () => {
    const jobs = [
      job(1, { id: 'a', status: 'running', progress: 10 }),
      ...[1, 2, 3, 4, 5].map((k) => ({
        ...job(1, { id: `w${k}`, kind: 'edit' as const, label: `Edit ${k}` }),
        created_at: 2000 + k,
      })),
    ];
    const { container } = render(MediaQueue, props(jobs));
    const shown = lines(container, 1);
    expect(shown).toHaveLength(5);
    expect(shown[3]).toBe('Waiting · 3 of 5 · Edit "Edit 3"');
    expect(shown[4]).toBe('and 2 more waiting');
    expect(row(container, 1).querySelectorAll('.queue-state')[4].getAttribute('title')).toBe(
      'Edit 4, Edit 5',
    );
  });

  it('a job refused for memory at its turn is Failed with the reason, and the next row goes on', () => {
    const jobs = [
      job(1, {
        status: 'failed',
        error: 'Editing needs about 11.2 GiB available',
        error_code: 'memory_at_start',
      }),
      job(2, { status: 'running', progress: 5 }),
    ];
    const { container } = render(MediaQueue, props(jobs, 2));
    const failed = row(container, 1).querySelector('.queue-state.failed');
    expect(failed?.textContent).toBe('Failed');
    expect(failed?.querySelector('svg')).toBeTruthy();
    expect(failed?.getAttribute('title')).toBe(
      "There was not enough free memory when this job's turn came. Close other apps and try again, or choose a smaller model or size.",
    );
    expect(failed?.getAttribute('title')).not.toContain('GiB');
    expect(lines(container, 2)).toEqual(['Running · 5%']);
  });
});

describe('F2 bar, lists & empties (B-2, D-5, D-6, H-2)', () => {
  it('D-6: uses SVG icons instead of raw IMG, VID, or ▶ text glyphs in media rows', () => {
    const items: MediaItem[] = [
      { ...media(1), preview_data_url: '' },
      { ...media(2), kind: 'video', name: 'clip.mp4', preview_data_url: '' },
    ];
    const { container } = render(MediaQueue, { ...props([], 2), items });
    const thumbs = [...container.querySelectorAll('.media-row .thumb')];
    expect(thumbs).toHaveLength(2);
    for (const thumb of thumbs) {
      const text = (thumb.textContent ?? '').trim();
      expect(text, 'raw glyph inside thumbnail').toBe('');
      expect(thumb.querySelector('svg')).not.toBeNull();
    }
    expect(container.querySelector('.media-row .thumb b svg')).not.toBeNull();
  });

  it('D-5: removes top + and puts Add files…, Add folder…, and More (Clear) in the media foot', async () => {
    const addFiles = vi.fn(async () => undefined);
    const clearMedia = vi.fn();
    const { container } = render(MediaQueue, { ...props([], 2), addFiles, clearMedia });
    expect(container.querySelector('.pane-heading .add-media')).toBeNull();
    const foot = container.querySelector('.media-actions') as HTMLElement;
    expect(foot).not.toBeNull();
    const footButtons = [
      ...foot.querySelectorAll<HTMLButtonElement>(':scope > button, :scope > .more-menu > button'),
    ];
    expect(footButtons.map((b) => b.textContent?.trim() || b.getAttribute('aria-label'))).toEqual([
      'Add files…',
      'Add folder…',
      'More media actions',
    ]);
    await fireEvent.click(footButtons[0]);
    expect(addFiles).toHaveBeenCalledWith(false);
    // Clear lives inside the More menu.
    expect(
      foot.querySelector('button[title="Cannot clear the list while a queue runs."]'),
    ).toBeNull();
    await fireEvent.click(footButtons[2]);
    const clearItem = foot.querySelector<HTMLButtonElement>('[role="menuitem"]');
    expect(clearItem?.textContent?.trim()).toBe('Clear');
    await fireEvent.click(clearItem!);
    expect(clearMedia).toHaveBeenCalledTimes(1);
  });

  it('B-2: virtual list exposes one Tab stop and navigates 500 rows with ArrowDown, ArrowUp, Home, End', async () => {
    const selectQueueMedia = vi.fn(async () => undefined);
    vi.spyOn(HTMLElement.prototype, 'clientHeight', 'get').mockImplementation(function (
      this: HTMLElement,
    ) {
      return this.classList.contains('media-list') ? 640 : 0;
    });
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: Element,
    ) {
      const height = this.classList.contains('media-row') ? 64 : 0;
      return { x: 0, y: 0, top: 0, left: 0, right: 0, bottom: height, width: 0, height } as DOMRect;
    });
    const view = render(MediaQueue, { ...props([], 500), selectQueueMedia });
    await vi.advanceTimersByTimeAsync(0);
    const tabbables = [
      ...view.container.querySelectorAll<HTMLButtonElement>('.media-list .media-select'),
    ].filter((b) => b.tabIndex === 0);
    expect(tabbables).toHaveLength(1);
    tabbables[0].focus();
    await fireEvent.keyDown(tabbables[0], { key: 'ArrowDown' });
    await vi.advanceTimersByTimeAsync(0);
    expect(selectQueueMedia).toHaveBeenLastCalledWith('p2');
    await fireEvent.keyDown(document.activeElement!, { key: 'End' });
    await vi.advanceTimersByTimeAsync(0);
    expect(selectQueueMedia).toHaveBeenLastCalledWith('p500');
    expect(
      document.activeElement?.closest('.media-row')?.querySelector('strong')?.textContent,
    ).toBe('p500.jpg');
    await fireEvent.keyDown(document.activeElement!, { key: 'Home' });
    await vi.advanceTimersByTimeAsync(0);
    expect(selectQueueMedia).toHaveBeenLastCalledWith('p1');
  });

  it('H-2: empty Inputs list shows muted No files yet with no CTA buttons', () => {
    const { container } = render(MediaQueue, props([], 0));
    expect(container.querySelector('.media-pane')?.textContent).toContain('No files yet');
    expect(container.querySelectorAll('.media-pane .empty-actions button')).toHaveLength(0);
    expect(container.querySelector('.media-pane button.button')).toBeNull();
  });
});

describe('W-23 queue add, reorder, and remove queued', () => {
  it('Add stays enabled while a queue runs', () => {
    const jobs = [job(1, { status: 'running', progress: 40 }), job(2)];
    const { container } = render(MediaQueue, { ...props(jobs, 2), locked: true });
    const addFilesBtn = container.querySelector<HTMLButtonElement>(
      '.media-actions button:first-child',
    )!;
    const addFolderBtn = container.querySelector<HTMLButtonElement>(
      '.media-actions button:nth-child(2)',
    )!;
    expect(addFilesBtn.textContent?.trim()).toBe('Add files…');
    expect(addFolderBtn.textContent?.trim()).toBe('Add folder…');
    expect(addFilesBtn.disabled).toBe(false);
    expect(addFolderBtn.disabled).toBe(false);
  });

  it('a waiting row moves with Alt+↓ and the host gets the new order', async () => {
    const reorderQueue = vi.fn(async (jobIds: string[]) => jobIds);
    const jobs = [
      job(1, { status: 'running', progress: 40 }),
      job(2, { id: 'j2', created_at: 1002 }),
      job(3, { id: 'j3', created_at: 1003 }),
    ];
    const { container } = render(MediaQueue, {
      ...props(jobs, 3),
      reorderQueue,
    } as Parameters<typeof MediaQueue>[1]);
    const select = row(container, 2).querySelector<HTMLButtonElement>('.media-select')!;
    select.focus();
    await fireEvent.keyDown(select, { key: 'ArrowDown', altKey: true });
    await vi.advanceTimersByTimeAsync(0);
    expect(reorderQueue).toHaveBeenCalledWith(['j3', 'j2']);
    const status = container.querySelector('[role="status"]');
    expect(status?.textContent?.trim()).toBe('p2.jpg is now 2 of 2 waiting.');
  });

  it('running and finished rows have no grip', () => {
    const jobs = [
      job(1, { status: 'completed', progress: 100, elapsed_seconds: 12 }),
      job(2, { status: 'running', progress: 40 }),
      job(3, { id: 'j3', created_at: 1003 }),
      job(4, { id: 'j4', created_at: 1004 }),
    ];
    const { container } = render(MediaQueue, props(jobs, 5));
    expect(row(container, 1).querySelector('.drag-grip')).toBeNull();
    expect(row(container, 2).querySelector('.drag-grip')).toBeNull();
    expect(row(container, 5).querySelector('.drag-grip')).toBeNull();
    expect(row(container, 5).querySelector('.queue-state')?.textContent).toBe('Not in this run');
    const grip3 = row(container, 3).querySelector<HTMLButtonElement>('.drag-grip');
    const grip4 = row(container, 4).querySelector<HTMLButtonElement>('.drag-grip');
    expect(grip3).not.toBeNull();
    expect(grip4).not.toBeNull();
    expect(grip3?.getAttribute('aria-label')).toBe('Move p3.jpg');
    expect(grip3?.getAttribute('title')).toBe('Drag to change the order (Alt+↑ and Alt+↓)');
  });

  it('names Option (⌥) in the drag tooltip on macOS and Alt on Windows', () => {
    const original = Object.getOwnPropertyDescriptor(navigator, 'platform');
    const jobs = [
      job(1, { status: 'running', progress: 40 }),
      job(2, { id: 'j2', created_at: 1002 }),
      job(3, { id: 'j3', created_at: 1003 }),
    ];
    try {
      Object.defineProperty(navigator, 'platform', { value: 'MacIntel', configurable: true });
      const mac = render(MediaQueue, props(jobs, 3));
      const macTitle = row(mac.container, 2).querySelector('.drag-grip')?.getAttribute('title');
      expect(macTitle).toBe('Drag to change the order (⌥↑ and ⌥↓)');
      expect(macTitle).not.toContain('Alt');
      cleanup();

      Object.defineProperty(navigator, 'platform', { value: 'Win32', configurable: true });
      const win = render(MediaQueue, props(jobs, 3));
      expect(row(win.container, 2).querySelector('.drag-grip')?.getAttribute('title')).toBe(
        'Drag to change the order (Alt+↑ and Alt+↓)',
      );
    } finally {
      if (original) Object.defineProperty(navigator, 'platform', original);
      else delete (navigator as unknown as Record<string, unknown>).platform;
    }
  });

  it('× takes a waiting row out of the queue and keeps the file', async () => {
    const removeMedia = vi.fn(async () => undefined);
    const removeQueued = vi.fn(async () => undefined);
    const jobs = [
      job(1, { status: 'running', progress: 40 }),
      job(2, { id: 'j2', created_at: 1002 }),
    ];
    const { container } = render(MediaQueue, {
      ...props(jobs, 2),
      removeMedia,
      removeQueued,
    } as Parameters<typeof MediaQueue>[1]);
    const removeBtn = row(container, 2).querySelector<HTMLButtonElement>('.remove')!;
    expect(removeBtn.getAttribute('aria-disabled')).toBeNull();
    expect(removeBtn.getAttribute('title')).toBe('Take out of the queue');
    await fireEvent.click(removeBtn);
    expect(removeQueued).toHaveBeenCalledWith('j2', 'p2');
    expect(removeMedia).not.toHaveBeenCalled();
  });
});

describe('W-13 chained upscale rows', () => {
  const rowTexts = (container: HTMLElement, n: number) =>
    [...row(container, n).querySelectorAll('.queue-state')].map((el) => el.textContent);

  it('a chained upscale names its edit', () => {
    const runningJobs: JobRecord[] = [
      job(2, {
        id: 'u2',
        kind: 'upscale',
        label: 'Upscale 2×',
        chained_from: 'e2',
        status: 'queued',
        created_at: 2000,
      }),
      job(2, {
        id: 'e2',
        kind: 'edit',
        label: 'Remove the cable',
        status: 'queued',
        created_at: 2000,
      }),
      job(1, {
        id: 'u1',
        kind: 'upscale',
        label: 'Upscale 2×',
        chained_from: 'e1',
        status: 'queued',
        created_at: 2000,
      }),
      job(1, {
        id: 'e1',
        kind: 'edit',
        label: 'Remove the cable',
        status: 'running',
        progress: 38,
        created_at: 2000,
      }),
    ];
    const running = render(MediaQueue, props(runningJobs, 2));
    expect(rowTexts(running.container, 1)).toEqual([
      'Edit · 38% · "Remove the cable"',
      'Waiting · 1 of 3 · Upscale 2× · after the edit',
    ]);
    expect(rowTexts(running.container, 2)).toEqual([
      'Waiting · 2 of 3 · Edit "Remove the cable"',
      'Waiting · 3 of 3 · Upscale 2× · after the edit',
    ]);
    running.unmount();

    const failedJobs: JobRecord[] = [
      job(1, {
        id: 'u1',
        kind: 'upscale',
        label: 'Upscale 2×',
        chained_from: 'e1',
        status: 'failed',
        error: 'Not started: the edit failed.',
        created_at: 2000,
      }),
      job(1, {
        id: 'e1',
        kind: 'edit',
        label: 'Remove the cable',
        status: 'failed',
        error: 'Editing ran out of memory.',
        created_at: 2000,
      }),
    ];
    const failed = render(MediaQueue, props(failedJobs, 1));
    expect(rowTexts(failed.container, 1)).toContain('Not started: the edit failed.');
  });
});

describe('W-22 #7 and #14: probe error rows', () => {
  it("an audio-only file has Can't open badge with plain reason in title and no Try again", () => {
    const audioOnly: MediaItem = {
      ...media(1),
      name: 'podcast.mp4',
      kind: 'video',
      width: 0,
      height: 0,
      probe_status: 'failed',
      probe_error_code: 'no_video',
      error: 'podcast.mp4 has no video.',
    };
    const { container } = render(MediaQueue, { ...props([], 1), items: [audioOnly] });
    const first = row(container, 1);
    const detail = first.querySelector('.media-copy > span');
    expect(detail?.textContent).toBe("Can't open");
    expect(detail?.querySelector('svg')).toBeTruthy();
    expect(detail?.getAttribute('title')).toBe('podcast.mp4 has no picture, only sound.');
    expect(detail?.classList.contains('probe-error')).toBe(true);
    expect(first.querySelector('button')?.textContent).not.toContain('Try again');
  });

  it("a video named .jpg shows Can't open badge with full reason in title", () => {
    const disguised: MediaItem = {
      ...media(1),
      name: 'holiday.jpg',
      kind: 'image',
      width: 0,
      height: 0,
      probe_status: 'failed',
      probe_error_code: 'video_as_image',
      error: 'holiday.jpg is damaged or is not a picture format LocalSR can read.',
    };
    const { container } = render(MediaQueue, { ...props([], 1), items: [disguised] });
    const detail = row(container, 1).querySelector('.media-copy > span');
    expect(detail?.textContent).toBe("Can't open");
    expect(detail?.querySelector('svg')).toBeTruthy();
    expect(detail?.getAttribute('title')).toBe(
      "holiday.jpg is a video with a picture's ending. Rename it to .mp4 or .mov and add it again.",
    );
    expect(detail?.classList.contains('probe-error')).toBe(true);
  });

  it('R2-7: offers row Try again only for source_changed, path_not_allowed, and cannot_run', async () => {
    const retryJob = vi.fn();
    const jobs = [
      job(1, { id: 'j-src', status: 'failed', error_code: 'source_changed', error: 'changed' }),
      job(2, { id: 'j-path', status: 'failed', error_code: 'path_not_allowed', error: 'path' }),
      job(3, { id: 'j-cannot', status: 'failed', error_code: 'cannot_run', error: 'cannot' }),
      job(4, { id: 'j-model', status: 'failed', error_code: 'model_missing', error: 'missing' }),
      job(5, {
        id: 'j-folder',
        status: 'failed',
        error_code: 'folder_not_writable',
        error: 'readonly',
      }),
      job(6, { id: 'j-plain', status: 'failed', error: 'unexpected crash' }),
    ];
    const { container } = render(MediaQueue, { ...props(jobs, 6), retryJob });
    for (const n of [1, 2, 3]) {
      const btn = row(container, n).querySelector<HTMLButtonElement>('button.row-retry');
      expect(btn?.textContent?.trim()).toBe('Try again');
    }
    for (const n of [4, 5, 6]) {
      expect(row(container, n).querySelector('button.row-retry')).toBeNull();
    }
    await fireEvent.click(row(container, 2).querySelector<HTMLButtonElement>('button.row-retry')!);
    expect(retryJob).toHaveBeenCalledTimes(1);
    expect(retryJob).toHaveBeenCalledWith('j-path');
  });
});

describe('GUI campaign rows (lane 452)', () => {
  it('marks a photo the window leaves out of Upscale all as Skipped, with the reason (A-09)', () => {
    const reason = 'A photo of 20000 × 200 px at 80000 × 800 px is larger than LocalSR writes.';
    const { container } = render(MediaQueue, {
      props: { ...props([], 2), skipReasons: new Map([['p2', reason]]) },
    });
    expect(row(container, 1).querySelector('.queue-state.skipped')).toBeNull();
    const badge = row(container, 2).querySelector<HTMLElement>('.queue-state.skipped');
    expect(badge?.textContent?.trim()).toBe('Skipped');
    expect(badge?.title).toBe(reason);
  });

  it('writes the megapixels in the reader`s number format and leaves out 0.0 MP (A-10)', () => {
    const tiny = { ...media(2), width: 1, height: 1 };
    const sized = { ...media(1), width: 1600, height: 1067 };
    setLocalePreference('de');
    try {
      const { container } = render(MediaQueue, {
        props: { ...props([], 2), items: [sized, tiny] },
      });
      expect(row(container, 1).textContent).toContain('1600 × 1067 · 1,7 MP');
      expect(row(container, 2).textContent).toContain('1 × 1');
      expect(row(container, 2).textContent).not.toContain('MP');
    } finally {
      setLocalePreference('en');
    }
  });
});
