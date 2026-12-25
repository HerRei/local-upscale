// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { afterEach, expect, describe, it, vi } from 'vitest';
import OutputsList from './OutputsList.svelte';
import { outputGroups } from './lib/compareOutputs';
import type { ComparePick, MediaItem, MediaResults, ResultSummary } from './lib/types';

afterEach(cleanup);

const media = {
  id: 'a',
  name: 'Lake.jpg',
  kind: 'image',
  width: 1600,
  height: 1067,
  preview_data_url: '',
} as MediaItem;

function result(id: string, overrides: Partial<ResultSummary> = {}): ResultSummary {
  return {
    job_id: id,
    completed_at: 1,
    status: 'completed',
    kind: 'upscale',
    output_path: `/out/${id}.png`,
    output_name: `${id}.png`,
    available: true,
    model_id: id,
    model_label: id,
    scale: 4,
    prompt: '',
    max_dimension: 0,
    stages: [],
    notes: '',
    elapsed_seconds: 31,
    ui: { quality: 'quick', content: 'photo', recipe_name: '', fixes: [] },
    ...overrides,
  };
}

const edit = (id: string, seconds: number, prompt: string, ui: ResultSummary['ui'] = null) =>
  result(id, {
    kind: 'edit',
    model_label: 'FLUX.2 klein 4B',
    scale: 0,
    max_dimension: 512,
    elapsed_seconds: seconds,
    prompt,
    ui,
  });

function mount(results: ResultSummary[]) {
  const histories = [{ media_id: 'a', results }] as MediaResults[];
  return render(OutputsList, {
    groups: outputGroups([media], histories),
    picks: [],
    togglePick: vi.fn(),
    clearPicks: vi.fn(),
    clearOutputs: vi.fn(),
    openCompare: vi.fn(),
    compareActive: false,
    shown: null,
    showResult: vi.fn(),
  });
}

it('lists an upscale and two edits of one input as three rows with their own labels', () => {
  mount([
    edit('e2', 61, 'Remove the boat'),
    edit('e1', 48, 'x'.repeat(400)),
    result('span', { model_label: 'SPAN ×4' }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  expect(within(list).getByText('3 outputs')).toBeTruthy();
  const rows = [...list.querySelectorAll<HTMLElement>('.media-copy')];
  expect(rows.map((row) => [...row.children].map((part) => part.textContent))).toEqual([
    ['Original', '1600 × 1067'],
    ['FLUX.2 klein 4B', '512 × 320 · PNG · 1:01', 'Remove the boat'],
    ['FLUX.2 klein 4B', '512 × 320 · PNG · 48 s', 'x'.repeat(400)],
    ['SPAN ×4', 'Quick · 4× · PNG · 31 s'],
  ]);
  const tips = [...list.querySelectorAll<HTMLElement>('.media-row > .media-select')].map((row) =>
    row.getAttribute('title'),
  );
  expect(tips[0]).toBe('Show the original');
  expect(tips[1]).toBe('Show this result\nRemove the boat');
  expect(tips[2]).toHaveLength('Show this result\n'.length + 121);
  expect(tips[2]?.endsWith('…')).toBe(true);
});

it('names the clean-up steps, so two runs of one preset differ (A2-17)', () => {
  mount([
    result('plain', { model_label: 'LocalSR Photo S', elapsed_seconds: 2 }),
    result('jpeg', {
      model_label: 'LocalSR Photo S',
      elapsed_seconds: 9,
      ui: { quality: 'quick', content: 'photo', recipe_name: '', fixes: ['jpeg'] },
    }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const lines = [...list.querySelectorAll<HTMLElement>('.media-copy')].map(
    (row) => row.children[1]?.textContent,
  );
  expect(lines).toContain('Quick · 4× · PNG · 2 s');
  expect(lines).toContain('Quick · JPEG artifacts · 4× · PNG · 9 s');
});

it('starts an Edit result with its quality, Quick or Best, and says nothing for a model without the choice', () => {
  const quality = (id: string, seconds: number, word: string) =>
    edit(id, seconds, 'x', { quality: word, content: '', recipe_name: '', fixes: [] });
  mount([quality('q', 24, 'quick'), quality('b', 161, 'best'), edit('k', 48, 'x')]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const lines = [...list.querySelectorAll<HTMLElement>('.media-copy')].map(
    (row) => row.children[1]?.textContent,
  );
  expect(lines).toEqual([
    '1600 × 1067',
    'Quick · 512 × 320 · PNG · 24 s',
    'Best · 512 × 320 · PNG · 2:41',
    '512 × 320 · PNG · 48 s',
  ]);
});

it('shows the photo size and Mask in the tooltip for a masked Edit result', () => {
  mount([
    result('em', {
      kind: 'edit',
      model_label: 'Qwen Image Edit 2511',
      scale: 0,
      max_dimension: 512,
      masked: true,
      elapsed_seconds: 55,
      prompt: 'Warm up the sky',
      ui: null,
    }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const rows = [...list.querySelectorAll<HTMLElement>('.media-copy')];
  expect(rows[1]?.children[1]?.textContent).toBe('1600 × 1067 · PNG · 55 s');
  const tip = list
    .querySelectorAll<HTMLElement>('.media-row > .media-select')[1]
    ?.getAttribute('title');
  expect(tip).toBe('Show this result\nWarm up the sky\nMask');
});

it('shows the instruction of an Edit result as one more line in the row (C4)', () => {
  mount([
    result('e1', {
      kind: 'edit',
      model_label: 'Qwen Image Edit 2511',
      scale: 0,
      max_dimension: 512,
      prompt: 'Make the sky\n  more   dramatic',
    }),
    result('plain'),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const rows = [...list.querySelectorAll<HTMLElement>('.media-copy')];
  expect(rows[1]?.querySelector('.edit-prompt')?.textContent).toBe('Make the sky more dramatic');
  expect(rows[2]?.querySelector('.edit-prompt')).toBeNull();
  expect(rows[0]?.querySelector('.edit-prompt')).toBeNull();
});

it('shows reference counts and Mask · references in the tooltip for Edit results', () => {
  mount([
    result('e1', {
      kind: 'edit',
      model_label: 'Qwen Image Edit 2511',
      scale: 0,
      max_dimension: 512,
      references: 1,
      prompt: 'Sky from image 2',
    }),
    result('e2', {
      kind: 'edit',
      model_label: 'Qwen Image Edit 2511',
      scale: 0,
      max_dimension: 512,
      masked: true,
      references: 2,
      prompt: 'Sky and jacket',
    }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const rows = list.querySelectorAll<HTMLElement>('.media-row > .media-select');
  expect(rows[1]?.getAttribute('title')).toBe('Show this result\nSky from image 2\n1 reference');
  expect(rows[2]?.getAttribute('title')).toBe(
    'Show this result\nSky and jacket\nMask · 2 references',
  );
});

const histories = (...ids: string[]) =>
  [{ media_id: 'a', results: ids.map((id) => result(id)) }] as MediaResults[];
const props = (ids: string[]) => ({
  groups: outputGroups([media], histories(...ids)),
  picks: [],
  togglePick: vi.fn(),
  clearPicks: vi.fn(),
  clearOutputs: vi.fn(),
  openCompare: vi.fn(),
  compareActive: false,
  shown: null,
  showResult: vi.fn(),
});

it('opens every group, names the header as a control and tells what a row click does', () => {
  render(OutputsList, props(['one']));
  const header = screen.getByRole('button', { name: /^Lake\.jpg\s*\d+ outputs?$/ });
  expect(header.getAttribute('aria-expanded')).toBe('true');
  expect(header.getAttribute('title')).toBe('Hide outputs');
  expect(header.textContent).toContain('1 output');
  expect(screen.getByRole('checkbox', { name: 'one, Lake.jpg' }).getAttribute('title')).toBe(
    'Pick for Compare',
  );
  expect(
    screen.getByRole('button', { name: /^Show one\b.*Lake\.jpg$/ }).getAttribute('title'),
  ).toBe('Show this result');
});

it('collapses by the header, keeps that choice while results change and opens for a new result', async () => {
  const view = render(OutputsList, props(['one']));
  const header = () => screen.getByRole('button', { name: /^Lake\.jpg\s*\d+ outputs?$/ });
  await fireEvent.click(header());
  expect(header().getAttribute('aria-expanded')).toBe('false');
  expect(header().getAttribute('title')).toBe('Show outputs');
  expect(screen.queryByRole('checkbox', { name: 'one, Lake.jpg' })).toBeNull();
  // The same results again: still collapsed.
  await view.rerender(props(['one']));
  expect(header().getAttribute('aria-expanded')).toBe('false');
  // A result that has just arrived opens its group.
  await view.rerender(props(['two', 'one']));
  expect(header().getAttribute('aria-expanded')).toBe('true');
  expect(screen.getByRole('checkbox', { name: 'two, Lake.jpg' })).toBeTruthy();
});

it('scrolls a new result into view unless the list was used in the last 10 seconds', async () => {
  const scroll = vi.fn();
  Element.prototype.scrollIntoView = scroll;
  const view = render(OutputsList, props(['one']));
  await view.rerender(props(['two', 'one']));
  await Promise.resolve();
  expect(scroll).toHaveBeenCalledWith({ block: 'nearest' });
  scroll.mockClear();
  await fireEvent.pointerDown(screen.getByRole('group', { name: 'Outputs' }));
  await view.rerender(props(['three', 'two', 'one']));
  await Promise.resolve();
  expect(scroll).not.toHaveBeenCalled();
});

it('says in one muted line that results appear as they finish', () => {
  render(OutputsList, { ...props([]), groups: [] });
  expect(screen.getByText('Results appear here as they finish.')).toBeTruthy();
});

describe('showing a result and picking it for Compare', () => {
  const original: ComparePick = { kind: 'original', media_id: 'a' };
  const output = (id: string): ComparePick => ({ kind: 'output', media_id: 'a', job_id: id });

  it('a click on the row shows it; the pick box at its end only picks', async () => {
    const options = props(['one', 'two']);
    render(OutputsList, options);
    await fireEvent.click(screen.getByRole('button', { name: /^Show two\b.*Lake\.jpg$/ }));
    expect(options.showResult).toHaveBeenCalledWith(output('two'));
    expect(options.togglePick).not.toHaveBeenCalled();
    await fireEvent.click(screen.getByRole('button', { name: /^Show Original\b.*Lake\.jpg$/ }));
    expect(options.showResult).toHaveBeenLastCalledWith(original);
    await fireEvent.click(screen.getByRole('checkbox', { name: 'one, Lake.jpg' }));
    expect(options.togglePick).toHaveBeenCalledWith(output('one'));
    expect(options.showResult).toHaveBeenCalledTimes(2);
  });

  it('Space on a focused row picks it and Enter shows it', async () => {
    const options = props(['one']);
    render(OutputsList, options);
    const row = screen.getByRole('button', { name: /^Show one\b.*Lake\.jpg$/ });
    await fireEvent.keyDown(row, { key: ' ' });
    expect(options.togglePick).toHaveBeenCalledWith(output('one'));
    expect(options.showResult).not.toHaveBeenCalled();
  });

  it('marks the shown row as selected and numbers the picked ones in the box', () => {
    const options = props(['one', 'two']);
    render(OutputsList, { ...options, shown: output('two'), picks: [output('one')] });
    const rows = [...document.querySelectorAll('.media-row')];
    expect(rows.map((row) => row.classList.contains('selected'))).toEqual([false, false, true]);
    const picked = screen.getByRole('checkbox', { name: 'one, Lake.jpg' });
    expect(picked.getAttribute('aria-checked')).toBe('true');
    expect(picked.getAttribute('title')).toBe('Picked for Compare, slot 1');
    expect(picked.querySelector('.slot-number')?.textContent).toBe('1');
    expect(
      screen.getByRole('checkbox', { name: 'two, Lake.jpg' }).querySelector('.slot-number'),
    ).toBeNull();
  });

  it('refuses a fifth pick but still shows that row', async () => {
    const options = props(['one', 'two']);
    const picks = [original, output('one'), { ...original, media_id: 'b' }, output('x')] as never[];
    render(OutputsList, { ...options, picks });
    const box = screen.getByRole('checkbox', { name: 'two, Lake.jpg' }) as HTMLButtonElement;
    expect(box.disabled).toBe(true);
    expect(box.title).toBe('Compare holds 4 at most. Unpick one first.');
    await fireEvent.click(screen.getByRole('button', { name: /^Show two\b.*Lake\.jpg$/ }));
    expect(options.showResult).toHaveBeenCalledWith(output('two'));
  });
});

it('picks video rows and originals with the same slot controls', async () => {
  const clip = { ...media, id: 'v', name: 'clip.mp4', kind: 'video' } as MediaItem;
  const output = result('v1', {
    kind: 'video',
    model_label: 'Frame by frame',
    size_bytes: 5,
    output_duration_seconds: 16.4,
    output_fps: 60,
    ui: null,
  });
  const showResult = vi.fn();
  const togglePick = vi.fn();
  render(OutputsList, {
    ...props([]),
    groups: outputGroups([clip], [{ media_id: 'v', results: [output] }] as MediaResults[]),
    showResult,
    togglePick,
  });
  const row = screen.getByRole('button', { name: /^Show Frame by frame\b.*clip\.mp4$/ });
  expect(row.textContent).toContain('4× · 0:16 · 60 fps · 5 B');
  expect(row.title).toContain('Took 31 s');
  await fireEvent.click(row);
  expect(showResult).toHaveBeenCalledWith({ kind: 'output', media_id: 'v', job_id: 'v1' });
  await fireEvent.keyDown(row, { key: ' ' });
  expect(togglePick).toHaveBeenCalledWith({ kind: 'output', media_id: 'v', job_id: 'v1' });
  const box = screen.getByRole('checkbox', { name: 'Frame by frame, clip.mp4' });
  expect(box.matches(':disabled')).toBe(false);
  expect(box.title).toBe('Pick for Compare');
  expect(screen.getByRole('checkbox', { name: 'Original, clip.mp4' }).matches(':disabled')).toBe(
    false,
  );
});

it('shows timing for video without interpolation and omits missing timing', () => {
  const clip = { ...media, kind: 'video' } as MediaItem;
  const outputs = [
    result('plain', { kind: 'video', output_duration_seconds: 16.4, output_fps: 15 }),
    result('unknown', { kind: 'video' }),
  ];
  render(OutputsList, {
    ...props([]),
    groups: outputGroups([clip], [{ media_id: 'a', results: outputs }] as MediaResults[]),
  });
  expect(screen.getByRole('button', { name: /^Show plain\b.*Lake\.jpg$/ }).textContent).toContain(
    '0:16 · 15 fps',
  );
  expect(
    screen.getByRole('button', { name: /^Show unknown\b.*Lake\.jpg$/ }).textContent,
  ).not.toContain('31 s');
});

it('disables the opposite media kind in both directions and resets after Unpick all', async () => {
  const clip = { ...media, id: 'v', name: 'clip.mp4', kind: 'video' } as MediaItem;
  const groups = outputGroups([media, clip], [
    { media_id: 'a', results: [result('one')] },
    { media_id: 'v', results: [result('v1', { kind: 'video' })] },
  ] as MediaResults[]);
  const options = { ...props([]), groups };
  const view = render(OutputsList, { ...options, picks: [{ kind: 'original', media_id: 'v' }] });
  const imageBox = () =>
    screen.getByRole('checkbox', { name: 'one, Lake.jpg' }) as HTMLButtonElement;
  const videoBox = () =>
    screen.getByRole('checkbox', { name: 'v1, clip.mp4' }) as HTMLButtonElement;
  expect(imageBox().disabled).toBe(true);
  expect(imageBox().title).toBe('Compare videos with videos');
  await fireEvent.keyDown(screen.getByRole('button', { name: /^Show one\b.*Lake\.jpg$/ }), {
    key: ' ',
  });
  expect(options.togglePick).not.toHaveBeenCalled();
  await view.rerender({ picks: [{ kind: 'original', media_id: 'a' }] });
  expect(videoBox().disabled).toBe(true);
  expect(videoBox().title).toBe('Compare images with images');
  await fireEvent.click(screen.getByRole('button', { name: 'Unpick all' }));
  expect(options.clearPicks).toHaveBeenCalledOnce();
  await view.rerender({ picks: [] });
  expect(imageBox().disabled).toBe(false);
  expect(videoBox().disabled).toBe(false);
});

it('flags kept partial video results with Unfinished and kept vs total duration', () => {
  const clip = {
    ...media,
    id: 'v',
    name: 'clip.mp4',
    kind: 'video',
    duration_seconds: 12,
  } as MediaItem;
  const outputs = [
    result('v-part', {
      kind: 'video',
      model_label: 'Frame by frame',
      output_name: 'clip_partial_0m05s.mp4',
      output_duration_seconds: 12,
      output_fps: 24,
      size_bytes: 1024,
      partial: true,
      kept_seconds: 5,
      ui: null,
    }),
    result('v-part-unknown', {
      kind: 'video',
      model_label: 'Frame by frame',
      output_duration_seconds: 0,
      partial: true,
      kept_seconds: 0,
      ui: null,
    }),
  ];
  render(OutputsList, {
    ...props([]),
    groups: outputGroups([clip], [{ media_id: 'v', results: outputs }] as MediaResults[]),
  });
  const rows = [...document.querySelectorAll<HTMLElement>('.media-copy')];
  expect(rows[1].textContent).toContain('Unfinished · 0:05 of 0:12');
  expect(rows[2].textContent).toContain('Unfinished');
});

it('counts a short kept video in frames and marks an unfinished photo with its tiles', () => {
  const clip = {
    ...media,
    id: 'v',
    name: 'clip.mov',
    kind: 'video',
    duration_seconds: 2,
    fps: 27,
  } as MediaItem;
  const histories = [
    {
      media_id: 'v',
      results: [
        result('v-two-frames', {
          kind: 'video',
          output_fps: 27,
          partial: true,
          kept_seconds: 0.074,
          kept_frames: 2,
          ui: null,
        }),
      ],
    },
    {
      media_id: 'a',
      results: [
        result('p-part', {
          output_name: 'Lake_upscaled_4x_partial.png',
          partial: true,
          finished_tiles: [
            [0, 0, 1024, 1024],
            [1024, 0, 1024, 1024],
            [2048, 0, 1024, 1024],
          ],
          total_tiles: 35,
        }),
      ],
    },
  ] as MediaResults[];
  render(OutputsList, { ...props([]), groups: outputGroups([clip, media], histories) });
  const rows = [...document.querySelectorAll<HTMLElement>('.media-copy')].map(
    (row) => row.textContent ?? '',
  );
  // Two frames of a two-second clip, never "0:00 of 0:02".
  expect(rows[1]).toContain('Unfinished · 2 of 54 frames');
  expect(rows[1]).not.toContain('0:00');
  expect(rows[3]).toContain('Unfinished · 3 of 35 tiles · Quick · 4×');
});

it('renders output group thumbnails from file-backed asset URLs', () => {
  const url = 'asset://localhost/%2Fcache%2Fpreviews%2Fthumb.jpg';
  const withUrl = { ...media, preview_data_url: url };
  const histories = [{ media_id: 'a', results: [result('span')] }] as MediaResults[];
  const { container } = render(OutputsList, {
    groups: outputGroups([withUrl], histories),
    picks: [],
    togglePick: vi.fn(),
    clearPicks: vi.fn(),
    clearOutputs: vi.fn(),
    openCompare: vi.fn(),
    compareActive: false,
    shown: null,
    showResult: vi.fn(),
  });
  const imgs = container.querySelectorAll('.thumb img');
  expect(imgs.length).toBeGreaterThan(0);
  expect(imgs[0]?.getAttribute('src')).toBe(url);
});

describe('a sequence result', () => {
  it('names its folder in the row', () => {
    const histories = [
      {
        media_id: 'a',
        results: [
          result('clip', {
            kind: 'video',
            output_path: '/out/Lake_x4.frames',
            output_name: 'Lake_x4.frames',
            output_fps: 24,
            scale: 4,
          }),
        ],
      },
    ] as MediaResults[];
    render(OutputsList, {
      groups: outputGroups([media], histories),
      picks: [],
      togglePick: vi.fn(),
      clearPicks: vi.fn(),
      clearOutputs: vi.fn(),
      openCompare: vi.fn(),
      showResult: vi.fn(),
      compareActive: false,
    });
    expect(screen.getByText(/Lake_x4\.frames/).textContent).toContain('24 fps · Lake_x4.frames');
  });

  it('a file result does not repeat its name', () => {
    mount([result('plain')]);
    expect(screen.queryByText(/plain\.png/)).toBeNull();
  });

  it('requests cleared thumbnails on demand and shows a video icon placeholder for videos', () => {
    const clip = {
      ...media,
      id: 'v',
      name: 'clip.mp4',
      kind: 'video',
      preview_data_url: '',
      probe_status: 'ready',
    } as MediaItem;
    const requestThumbnail = vi.fn();
    const { container } = render(OutputsList, {
      ...props([]),
      groups: outputGroups([clip], [
        { media_id: 'v', results: [result('v1', { kind: 'video' })] },
      ] as MediaResults[]),
      thumbnailsActive: true,
      requestThumbnail,
    });
    const thumbs = [...container.querySelectorAll('.thumb')];
    expect(thumbs.length).toBeGreaterThan(0);
    for (const thumb of thumbs) {
      expect((thumb.textContent ?? '').trim()).toBe('');
      expect(thumb.querySelector('svg')).not.toBeNull();
    }
    expect(requestThumbnail).toHaveBeenCalledWith(clip);
  });
});

it('labels a resize-only output Resized and omits Quick when no model ran', () => {
  mount([
    result('resize-1', {
      model_id: '',
      model_label: 'Resized',
      scale: 0,
      stages: [],
      notes: 'Resized to 10 × 5 px; no model ran.',
      elapsed_seconds: 0.1,
      ui: { quality: 'quick', content: 'photo', recipe_name: '', fixes: [] },
    }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const rows = [...list.querySelectorAll<HTMLElement>('.media-copy')];
  expect(rows.map((row) => [...row.children].map((part) => part.textContent))).toEqual([
    ['Original', '1600 × 1067'],
    ['Resized', 'PNG · 0 s'],
  ]);
});

it('shows the output image format so PNG and JPEG results of the same photo are distinct', () => {
  mount([
    result('jpg-1', {
      model_label: 'LocalSR Photo S',
      output_path: '/out/Lake_upscaled.jpg',
      output_name: 'Lake_upscaled.jpg',
    }),
    result('png-1', {
      model_label: 'LocalSR Photo S',
      output_path: '/out/Lake_upscaled.png',
      output_name: 'Lake_upscaled.png',
    }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const rows = [...list.querySelectorAll<HTMLElement>('.media-copy')].map(
    (row) => row.children[1]?.textContent,
  );
  expect(rows).toEqual(['1600 × 1067', 'Quick · 4× · JPEG · 31 s', 'Quick · 4× · PNG · 31 s']);
});

it('a skipped fix is named on the card', () => {
  mount([
    result('skip-1', {
      model_label: 'SPAN ×4',
      skipped: [
        { step: 'Faces', reason: 'not enough memory' },
        { step: 'Noise', reason: 'unstable values' },
      ],
    }),
  ]);
  const list = screen.getByRole('group', { name: 'Outputs' });
  const notes = [...list.querySelectorAll<HTMLElement>('.media-copy .status-note')].map(
    (node) => node.textContent,
  );
  expect(notes).toEqual(['Skipped: Faces, not enough memory', 'Skipped: Noise, unstable values']);
});

it('a missing file manager offers Copy path', async () => {
  vi.useFakeTimers();
  const writeText = vi.fn(async () => undefined);
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText },
  });
  try {
    const revealResult = vi.fn(async () => {
      throw { code: 'no_handler', path_or_url: '/out/span.png' };
    });
    const histories = [{ media_id: 'a', results: [result('span')] }] as MediaResults[];
    render(OutputsList, {
      groups: outputGroups([media], histories),
      picks: [],
      togglePick: vi.fn(),
      clearPicks: vi.fn(),
      clearOutputs: vi.fn(),
      openCompare: vi.fn(),
      compareActive: false,
      shown: null,
      showResult: vi.fn(),
      revealResult,
    });

    await fireEvent.click(screen.getByRole('button', { name: /Reveal/i }));
    await Promise.resolve();
    await tick();
    const status = screen.getByRole('status');
    expect(status.textContent).toContain('No file manager is set up on this system.');
    const copyBtn = within(status).getByRole('button', { name: 'Copy path' });
    await fireEvent.click(copyBtn);
    await Promise.resolve();
    await tick();
    expect(writeText).toHaveBeenCalledWith('/out/span.png');
    expect(within(status).getByRole('button', { name: 'Copied' })).toBeTruthy();

    vi.advanceTimersByTime(2000);
    await tick();
    expect(within(status).getByRole('button', { name: 'Copy path' })).toBeTruthy();
    vi.advanceTimersByTime(6000);
    await tick();
    expect(screen.queryByRole('status')).toBeNull();
  } finally {
    vi.useRealTimers();
  }
});

describe('#248 Move to Trash in OutputsList', () => {
  const originalPlatform = Object.getOwnPropertyDescriptor(Navigator.prototype, 'platform');
  function setPlatform(value: string) {
    Object.defineProperty(Navigator.prototype, 'platform', {
      configurable: true,
      get: () => value,
    });
  }
  afterEach(() => {
    if (originalPlatform) {
      Object.defineProperty(Navigator.prototype, 'platform', originalPlatform);
    }
  });

  it('adds a compact trash button on result rows only, never on Original, with OS-specific Trash/Recycle Bin labels', async () => {
    setPlatform('MacIntel');
    const trashResult = vi.fn(async () => undefined);
    const view = render(OutputsList, {
      ...props(['one', 'two']),
      trashResult,
    });
    const list = screen.getByRole('group', { name: 'Outputs' });
    const rows = [...list.querySelectorAll('.media-row')];
    expect(rows).toHaveLength(3);
    // Original row never gets a trash/remove button.
    expect(rows[0].querySelector('.row-trash')).toBeNull();
    const firstBtn = rows[1].querySelector<HTMLButtonElement>('.row-trash');
    expect(firstBtn).not.toBeNull();
    expect(firstBtn?.getAttribute('aria-label')).toBe('Move one.png to the Trash');
    expect(firstBtn?.getAttribute('title')).toBe('Move one.png to the Trash');
    await fireEvent.click(firstBtn!);
    expect(trashResult).toHaveBeenCalledWith('a', expect.objectContaining({ job_id: 'one' }));

    view.unmount();
    setPlatform('Win32');
    render(OutputsList, {
      ...props(['one']),
      trashResult,
    });
    const winBtn = screen.getByRole('button', { name: 'Move one.png to the Recycle Bin' });
    expect(winBtn.getAttribute('title')).toBe('Move one.png to the Recycle Bin');
  });

  it('offers Remove from list for File missing rows and calls hideResult without touching disk', async () => {
    setPlatform('MacIntel');
    const trashResult = vi.fn(async () => undefined);
    const hideResult = vi.fn(async () => undefined);
    const histories = [
      { media_id: 'a', results: [result('gone', { available: false })] },
    ] as MediaResults[];
    render(OutputsList, {
      ...props([]),
      groups: outputGroups([media], histories),
      trashResult,
      hideResult,
    });
    const btn = screen.getByRole('button', { name: 'Remove from list' });
    expect(btn.getAttribute('title')).toBe('Remove from list');
    await fireEvent.click(btn);
    expect(hideResult).toHaveBeenCalledWith('a', expect.objectContaining({ job_id: 'gone' }));
    expect(trashResult).not.toHaveBeenCalled();
  });

  it('disables the row trash button with exact reasons when in Inputs or used by a queued job', () => {
    setPlatform('MacIntel');
    const blockMap: Record<string, string> = {
      inInputs: 'This file is also in Inputs. Remove it there first.',
      inQueue: 'A job in the queue uses this file.',
    };
    render(OutputsList, {
      ...props(['inInputs', 'inQueue', 'free']),
      trashResult: vi.fn(),
      trashBlockReason: (entry: ResultSummary) => blockMap[entry.job_id] ?? '',
    });
    const inInputsBtn = screen.getByRole('button', {
      name: 'Move inInputs.png to the Trash',
    }) as HTMLButtonElement;
    expect(inInputsBtn.disabled).toBe(true);
    expect(inInputsBtn.title).toBe('This file is also in Inputs. Remove it there first.');

    const inQueueBtn = screen.getByRole('button', {
      name: 'Move inQueue.png to the Trash',
    }) as HTMLButtonElement;
    expect(inQueueBtn.disabled).toBe(true);
    expect(inQueueBtn.title).toBe('A job in the queue uses this file.');

    const freeBtn = screen.getByRole('button', {
      name: 'Move free.png to the Trash',
    }) as HTMLButtonElement;
    expect(freeBtn.disabled).toBe(false);
  });

  it('triggers row trash with Meta+Backspace on macOS and Delete on Windows/Linux, never on Original or disabled rows', async () => {
    setPlatform('MacIntel');
    const trashResult = vi.fn(async () => undefined);
    const view = render(OutputsList, {
      ...props(['one', 'blocked']),
      trashResult,
      trashBlockReason: (entry: ResultSummary) =>
        entry.job_id === 'blocked' ? 'A job in the queue uses this file.' : '',
    });
    const origBtn = screen.getByRole('button', { name: /^Show Original\b/ });
    await fireEvent.keyDown(origBtn, { key: 'Backspace', metaKey: true });
    expect(trashResult).not.toHaveBeenCalled();

    const blockedBtn = screen.getByRole('button', { name: /^Show blocked\b/ });
    await fireEvent.keyDown(blockedBtn, { key: 'Backspace', metaKey: true });
    expect(trashResult).not.toHaveBeenCalled();

    const oneBtn = screen.getByRole('button', { name: /^Show one\b/ });
    // Plain Delete does not trigger on macOS.
    await fireEvent.keyDown(oneBtn, { key: 'Delete' });
    expect(trashResult).not.toHaveBeenCalled();
    await fireEvent.keyDown(oneBtn, { key: 'Backspace', metaKey: true });
    expect(trashResult).toHaveBeenCalledTimes(1);

    view.unmount();
    trashResult.mockClear();
    setPlatform('Linux x86_64');
    render(OutputsList, {
      ...props(['one']),
      trashResult,
    });
    const linuxBtn = screen.getByRole('button', { name: /^Show one\b/ });
    await fireEvent.keyDown(linuxBtn, { key: 'Delete' });
    expect(trashResult).toHaveBeenCalledTimes(1);
  });

  it('shows inline error states for no_trash, in_use, and generic failure with their action buttons', async () => {
    setPlatform('MacIntel');
    const revealResult = vi.fn(async () => undefined);
    const trashResult = vi.fn(async () => undefined);
    const onShowTrashDetails = vi.fn();

    const view = render(OutputsList, {
      ...props(['one']),
      revealResult,
      trashResult,
      onShowTrashDetails,
      trashError: {
        jobId: 'one',
        mediaId: 'a',
        name: 'one.png',
        path: '/out/one.png',
        kind: 'no_trash' as const,
      },
    });
    const noTrashAlert = screen.getByRole('alert');
    expect(noTrashAlert.textContent).toContain(
      'one.png was left where it is: this folder has no Trash.',
    );
    await fireEvent.click(within(noTrashAlert).getByRole('button', { name: 'Show in Finder' }));
    expect(revealResult).toHaveBeenCalledWith('/out/one.png');

    await view.rerender({
      trashError: {
        jobId: 'one',
        mediaId: 'a',
        name: 'one.png',
        path: '/out/one.png',
        kind: 'in_use' as const,
      },
    });
    const inUseAlert = screen.getByRole('alert');
    expect(inUseAlert.textContent).toContain(
      'one.png is open in another app. Close it there and try again.',
    );
    await fireEvent.click(within(inUseAlert).getByRole('button', { name: 'Try again' }));
    expect(trashResult).toHaveBeenCalledWith('a', expect.objectContaining({ job_id: 'one' }));

    await view.rerender({
      trashError: {
        jobId: 'one',
        mediaId: 'a',
        name: 'one.png',
        path: '/out/one.png',
        kind: 'error' as const,
        raw: 'permission denied',
      },
    });
    const genericAlert = screen.getByRole('alert');
    expect(genericAlert.textContent).toContain('LocalSR could not move one.png to the Trash.');
    await fireEvent.click(within(genericAlert).getByRole('button', { name: 'Details' }));
    expect(onShowTrashDetails).toHaveBeenCalledWith(
      expect.objectContaining({ jobId: 'one', raw: 'permission denied' }),
    );
  });

  it('replaces the foot Clear button with a More icon button offering Clear list and Move all {n} to Trash…', async () => {
    setPlatform('MacIntel');
    const clearOutputs = vi.fn();
    const trashAllOutputs = vi.fn();
    render(OutputsList, {
      ...props(['one', 'two']),
      clearOutputs,
      trashAllOutputs,
    });
    expect(screen.queryByRole('button', { name: 'Clear' })).toBeNull();
    const more = screen.getByRole('button', { name: 'More output actions' });
    await fireEvent.click(more);
    const menu = screen.getByRole('menu', { name: 'More output actions' });
    expect(within(menu).getByRole('menuitem', { name: 'Clear list' })).toBeTruthy();
    const moveAll = within(menu).getByRole('menuitem', { name: 'Move 2 to Trash…' });
    await fireEvent.click(moveAll);
    expect(trashAllOutputs).toHaveBeenCalledTimes(1);
  });
});

describe('room for the row buttons', () => {
  it('the room the Inputs ✕ needs is not taken again from an Outputs row', () => {
    // An Outputs row already ends its text before its trash button; the Inputs rule as well cut
    // the duration ("Best · 4× · PNG · 1:04") down to "…" on a selected or hovered row.
    const css = readFileSync(join(process.cwd(), 'src/styles.css'), 'utf8');
    const rule = css.match(/([^{}]*)\{\s*padding-right:\s*calc\(24px \+ var\(--space-2\)\);\s*\}/);
    const selectors = (rule?.[1] ?? '')
      .replace(/\/\*[\s\S]*?\*\//g, '')
      .split(',')
      .map((selector) => selector.trim())
      .filter(Boolean);
    expect(selectors.length).toBeGreaterThan(0);
    for (const selector of selectors) {
      expect(selector).toMatch(/^\.media-row:has\(> \.(remove|row-retry)\b/);
    }
  });
});
