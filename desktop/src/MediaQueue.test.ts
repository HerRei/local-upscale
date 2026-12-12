// @vitest-environment jsdom
import { cleanup, fireEvent, render } from '@testing-library/svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import MediaQueue from './MediaQueue.svelte';
import type { JobRecord, MediaItem } from './lib/types';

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
    expect((bar.firstElementChild as HTMLElement).style.width).toBe('38%');
    expect(row(container, 2).classList.contains('running')).toBe(true);
    expect(row(container, 3).classList.contains('running')).toBe(false);
    const text = (n: number) => row(container, n).querySelector('.queue-state');
    expect(text(2)?.textContent).toBe('Running · 38%');
    expect(text(2)?.getAttribute('title')).toBe('Running SPAN ×4');
    expect(text(3)?.textContent).toBe('Queued');
    expect(text(1)?.textContent).toBe('Done · 31 s');
    expect(text(4)?.textContent).toBe('Could not finish');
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

  it('shows an empty track without a value while the progress is not known', () => {
    const { container } = render(MediaQueue, props([job(1, { status: 'starting' })], 1));
    const bar = container.querySelector('[role="progressbar"]')!;
    expect(bar.hasAttribute('aria-valuenow')).toBe(false);
    expect(bar.querySelector('i')).toBeNull();
  });

  it('scrolls the list to a picture that starts running when the list was left alone', async () => {
    const view = render(MediaQueue, props([job(1, { status: 'running', progress: 5 }), job(2)]));
    await vi.advanceTimersByTimeAsync(0);
    scrolled = [];
    await view.rerender(
      props([job(1, { status: 'completed' }), job(2, { status: 'running', progress: 1 })]),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(scrolled).toEqual([row(view.container, 2)]);
  });

  it('does not scroll within 10 seconds of the user using the list, then follows again', async () => {
    const view = render(MediaQueue, props([job(1, { status: 'running', progress: 5 }), job(2)]));
    await vi.advanceTimersByTimeAsync(0);
    scrolled = [];
    await fireEvent.wheel(view.container.querySelector('.media-list')!);
    vi.setSystemTime(100_000 + 9_000);
    await view.rerender(
      props([job(1, { status: 'completed' }), job(2, { status: 'running', progress: 1 })]),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(scrolled).toEqual([]);
    vi.setSystemTime(100_000 + 11_000);
    await view.rerender(
      props([
        job(1, { status: 'completed' }),
        job(2, { status: 'completed' }),
        job(3, { status: 'running', progress: 1 }),
      ]),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(scrolled).toEqual([row(view.container, 3)]);
  });

  it('never moves the focus or the selection', async () => {
    const view = render(MediaQueue, props([job(1, { status: 'running', progress: 5 }), job(2)]));
    const focused = view.container.querySelector<HTMLElement>('.media-select')!;
    focused.focus();
    await view.rerender(
      props([job(1, { status: 'completed' }), job(2, { status: 'running', progress: 1 })]),
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(document.activeElement).toBe(focused);
    expect(row(view.container, 1).classList.contains('selected')).toBe(true);
  });
});

describe('Removing while a batch runs', () => {
  const sentence = 'Cannot remove while it is running. Cancel the run instead.';
  const remove = (container: HTMLElement, n: number) =>
    row(container, n).querySelector<HTMLButtonElement>('.remove')!;

  it('keeps the running picture in the list, with the reason, and lets the others go', async () => {
    const jobs = [
      job(1, { status: 'completed', progress: 100 }),
      job(2, { status: 'running', progress: 38 }),
      job(3),
      job(4),
    ];
    const removeMedia = vi.fn(async () => undefined);
    const { container } = render(MediaQueue, { ...props(jobs), removeMedia });
    expect(remove(container, 2).getAttribute('aria-disabled')).toBe('true');
    expect(remove(container, 2).getAttribute('title')).toBe(sentence);
    expect(remove(container, 2).getAttribute('aria-description')).toBe(sentence);
    for (const n of [1, 3, 4]) {
      expect(remove(container, n).hasAttribute('aria-disabled')).toBe(false);
      expect(remove(container, n).hasAttribute('title')).toBe(false);
    }
    await fireEvent.click(remove(container, 2));
    expect(removeMedia).toHaveBeenCalledWith('p2');
  });

  it('keeps both lanes and the queued photos the engine already holds', () => {
    const jobs = [
      job(1, { status: 'running', progress: 38 }),
      job(2, { status: 'running', progress: 71 }),
      job(3),
      job(4),
    ];
    const { container } = render(MediaQueue, { ...props(jobs), engineJobIds: ['j1', 'j2', 'j3'] });
    expect(
      [1, 2, 3, 4].map((n) => remove(container, n).getAttribute('aria-disabled') === 'true'),
    ).toEqual([true, true, true, false]);
  });

  it('keeps Clear unavailable with its reason while a queue runs', () => {
    const { container } = render(MediaQueue, props([job(1, { status: 'running' })]));
    const clear = [...container.querySelectorAll<HTMLButtonElement>('.media-actions button')].find(
      (button) => button.textContent === 'Clear',
    )!;
    expect(clear.disabled).toBe(true);
    expect(clear.getAttribute('title')).toBe('Cannot clear the list while a queue runs.');
  });
});

describe('row styles', () => {
  it('stops the shine under reduced motion and avoids width transitions on progress bars', async () => {
    const { readFileSync } = await import('node:fs');
    const css = readFileSync('src/styles.css', 'utf8');
    expect(css).toMatch(
      /\.row-progress i::after \{[^}]*animation: progress-shine 1\.6s linear infinite/,
    );
    expect(css).toMatch(
      /@media \(prefers-reduced-motion: reduce\) \{[^}]*\.row-progress i::after \{\s*animation: none/,
    );
    expect(css).not.toMatch(/\.row-progress i \{[^}]*transition:\s*width/);
    expect(css).not.toMatch(/\.progress i \{[^}]*transition:\s*width/);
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
    expect(state?.textContent).toBe('Could not finish');
    expect(state?.getAttribute('title')).not.toContain('[libx265');
    expect(state?.getAttribute('title')).toBe(
      'FFmpeg could not encode the video; try another codec or format.',
    );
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
