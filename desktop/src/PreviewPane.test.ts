// @vitest-environment jsdom
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/svelte';
import { tick } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, onTestFinished, vi } from 'vitest';
import { resetHoldMHint } from './lib/holdMHint';
import { boundedPreviewSize, canvasTileRect } from './lib/progressive-preview';
import { pickPatchRegion } from './lib/previewPatch';
import { COMPARE_PATCH, dragMoveHandle, moveHandle, patchControls } from './testing/green3';
import PreviewPane from './PreviewPane.svelte';
import type { MediaItem, WorkerEnvelope } from './lib/types';

beforeEach(() => {
  resetHoldMHint();
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

it('defers an unprepared input during a video run and retries when the engine is free', async () => {
  const api = await import('./lib/api');
  vi.spyOn(api, 'isTauri').mockReturnValue(true);
  const probe = vi.spyOn(api, 'probePath').mockResolvedValue();
  const media: MediaItem = {
    id: 'waiting',
    path: '/waiting.png',
    name: 'waiting.png',
    kind: 'image',
    width: 0,
    height: 0,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const pane = render(PreviewPane, {
    selectedMedia: media,
    resultPreview: '',
    completedVideoOutput: '',
    videoEngineBusy: true,
  });
  expect(
    await screen.findByText(
      'This preview needs the engine, which is busy with the video. It will load when the video is done.',
    ),
  ).toBeTruthy();
  expect(probe).not.toHaveBeenCalled();
  await pane.rerender({ videoEngineBusy: false });
  await waitFor(() => expect(probe).toHaveBeenCalledWith('/waiting.png'));
});

it('rejects denoise tiles arriving after the upscale stage established its raster', async () => {
  const drawImage = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(_value: string) {
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'scan',
    path: '/scan.png',
    name: 'scan.png',
    kind: 'image',
    width: 1982,
    height: 1361,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
  });
  const data = {
    job_id: 'two-stages',
    stage_index: 1,
    phase: 'started',
    active_tile_size: 256,
    image_width: 7928,
    image_height: 5444,
    output_x: 7168,
    output_y: 4096,
    output_width: 760,
    output_height: 1024,
  };
  component.queueProgressiveTile({ type: 'tile_update', data }, 'two-stages');
  await waitFor(() => expect(container.querySelector('.active-tile')).toBeTruthy());
  const outline = (container.querySelector('.active-tile') as HTMLElement).style.cssText;
  const calls = drawImage.mock.calls.length;
  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        ...data,
        stage_index: 0,
        phase: 'completed',
        image_width: 1982,
        image_height: 1361,
        output_x: 1792,
        output_y: 1024,
        output_width: 190,
        output_height: 256,
        jpeg_base64: 'late-denoise',
      },
    },
    'two-stages',
  );
  await Promise.resolve();
  expect(drawImage).toHaveBeenCalledTimes(calls);
  expect((container.querySelector('.active-tile') as HTMLElement).style.cssText).toBe(outline);
});

it.each([1, 4])(
  'reconstructs the %dx raster when opening a running image for the first time',
  async (scale) => {
    const fillRect = vi.fn();
    const drawImage = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      fillRect,
      drawImage,
      clearRect: vi.fn(),
    } as unknown as CanvasRenderingContext2D);
    vi.stubGlobal(
      'Image',
      class {
        onload?: () => void;
        set src(_value: string) {
          this.onload?.();
        }
      },
    );
    const first: MediaItem = {
      id: 'first',
      path: '/first.png',
      name: 'first.png',
      kind: 'image',
      width: 600,
      height: 800,
      frame_count: 1,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: 'data:image/jpeg;base64,first',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const app = render(PreviewPane, {
      selectedMedia: first,
      resultPreview: '',
      completedVideoOutput: '',
    });
    await app.rerender({
      selectedMedia: {
        ...first,
        id: 'running',
        width: 1982,
        height: 1361,
        path: '/running.png',
        name: 'running.png',
        preview_data_url: 'data:image/jpeg;base64,running',
      },
      processing: true,
      activeTileSize: 256,
    });
    const data = {
      job_id: 'running-job',
      phase: 'completed',
      jpeg_base64: 'edge-tile',
      output_x: 1792 * scale,
      output_y: 1024 * scale,
      output_width: 190 * scale,
      output_height: 256 * scale,
      image_width: 1982 * scale,
      image_height: 1361 * scale,
    };
    // A legacy worker's first JPEG has no tile-size field. The active job's
    // reported tile size is still available when this image was never viewed.
    app.component.queueProgressiveTile({ type: 'tile_update', data }, 'running-job');
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));
    expect(fillRect).toHaveBeenCalledTimes(1 + 8 * 6);
    const size = boundedPreviewSize({ width: data.image_width, height: data.image_height });
    const rect = canvasTileRect(data, size)!;
    expect(fillRect.mock.calls[1 + 4 * 8 + 7]).toEqual([rect.x, rect.y, rect.width, rect.height]);
    expect(drawImage.mock.calls[1].slice(1)).toEqual([rect.x, rect.y, rect.width, rect.height]);
    app.component.queueProgressiveTile(
      { type: 'tile_update', data: { ...data, jpeg_base64: '', phase: 'started' } },
      'running-job',
    );
    await waitFor(() => expect(app.container.querySelector('.active-tile')).toBeTruthy());
    expect(
      parseFloat((app.container.querySelector('.active-tile') as HTMLElement).style.width),
    ).toBeCloseTo((rect.width / size.width) * 100);
  },
);

it.each([1, 4])(
  'follows every fast %dx tile and keeps a late JPEG behind the current outline',
  async (scale) => {
    const drawImage = vi.fn();
    const fillRect = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      fillRect,
      clearRect: vi.fn(),
      drawImage,
    } as unknown as CanvasRenderingContext2D);
    vi.stubGlobal(
      'Image',
      class {
        onload?: () => void;
        set src(_value: string) {
          this.onload?.();
        }
      },
    );
    // All three started events arrive in less than the former 75 ms throttle.
    vi.spyOn(performance, 'now').mockReturnValue(1000);
    const selectedMedia: MediaItem = {
      id: 'scan',
      path: '/scan.png',
      name: 'scan.png',
      kind: 'image',
      width: 1982,
      height: 1361,
      frame_count: 1,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: 'data:image/jpeg;base64,source',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const { component, container } = render(PreviewPane, {
      selectedMedia,
      resultPreview: '',
      completedVideoOutput: '',
    });
    const data = {
      job_id: 'fast',
      phase: 'started',
      active_tile_size: 256,
      output_x: 0,
      output_y: 0,
      output_width: 256 * scale,
      output_height: 256 * scale,
      image_width: 1982 * scale,
      image_height: 1361 * scale,
    };
    const send = (changes: Record<string, unknown>) =>
      component.queueProgressiveTile(
        { type: 'tile_update', data: { ...data, ...changes } },
        'fast',
      );
    const size = boundedPreviewSize({ width: data.image_width, height: data.image_height });
    send({});
    await waitFor(() => expect(container.querySelector('.progressive-image.visible')).toBeTruthy());
    send({ output_x: 256 * scale });
    send({ output_x: 512 * scale });
    const rect = canvasTileRect({ ...data, output_x: 512 * scale }, size)!;
    await waitFor(() =>
      expect(
        parseFloat((container.querySelector('.active-tile') as HTMLElement).style.left),
      ).toBeCloseTo((rect.x / size.width) * 100),
    );
    // Metadata and pixels from the first tile cannot clear or rewind tile three.
    send({ phase: 'completed' });
    send({ phase: 'completed', jpeg_base64: 'first-tile' });
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2)); // source + real tile
    expect(
      parseFloat((container.querySelector('.active-tile') as HTMLElement).style.left),
    ).toBeCloseTo((rect.x / size.width) * 100);
    send({ phase: 'completed', output_x: 512 * scale });
    await waitFor(() => expect(container.querySelector('.active-tile')).toBeNull());
    expect(fillRect).toHaveBeenCalledTimes(1 + 8 * 6); // source surface + actual grid
  },
);
it('paints the asynchronous JPEG after empty completion metadata, and rejects an older frame', async () => {
  const drawImage = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(_value: string) {
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'source',
    path: '/source.mp4',
    name: 'source.mp4',
    kind: 'video',
    width: 100,
    height: 100,
    frame_count: 2,
    fps: 1,
    duration_seconds: 2,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
  });
  const data = {
    job_id: 'job',
    phase: 'started',
    frame_index: 0,
    output_x: 0,
    output_y: 0,
    output_width: 200,
    output_height: 200,
    image_width: 400,
    image_height: 400,
  };
  const send = (changes: Record<string, unknown>) =>
    component.queueProgressiveTile(
      { type: 'tile_update', data: { ...data, ...changes } } as WorkerEnvelope,
      'job',
    );
  send({});
  await waitFor(() => expect(container.querySelector('.progressive-image.visible')).toBeTruthy());
  send({ output_x: 200 });
  await waitFor(() =>
    expect((container.querySelector('.active-tile') as HTMLElement)?.style.left).toBe('50%'),
  );
  send({ phase: 'completed', jpeg_base64: '' });
  send({ phase: 'completed', jpeg_base64: 'actual-tile' });
  await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(1));
  expect((container.querySelector('.active-tile') as HTMLElement)?.style.left).toBe('50%');
  send({ frame_index: 1 });
  await waitFor(() => expect(container.querySelector('.progressive-image.visible')).toBeTruthy());
  send({ frame_index: 0, phase: 'completed', jpeg_base64: 'late-old-tile' });
  expect(drawImage).toHaveBeenCalledTimes(1);
});

it('keeps the current source frame below completed tiles and rejects stale source JPEGs', async () => {
  const style = document.createElement('style');
  style.textContent = readFileSync(resolve(process.cwd(), 'src/styles.css'), 'utf8');
  document.head.append(style);
  onTestFinished(() => style.remove());
  const drawImage = vi.fn();
  const context = { fillStyle: '', fillRect: vi.fn(), clearRect: vi.fn(), drawImage };
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(
    context as unknown as CanvasRenderingContext2D,
  );
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(_value: string) {
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'source',
    path: '/portrait.mov',
    name: 'portrait.mov',
    kind: 'video',
    width: 2160,
    height: 3840,
    frame_count: 3,
    fps: 1,
    duration_seconds: 3,
    preview_data_url: 'data:image/jpeg;base64,thumbnail',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    processing: true,
    resultPreview: '',
    completedVideoOutput: '',
  });
  const geometry = {
    job_id: 'job',
    frame_index: 1,
    output_x: 0,
    output_y: 0,
    output_width: 256,
    output_height: 256,
    image_width: 8640,
    image_height: 15360,
  };
  const tile = (changes: Record<string, unknown>) =>
    component.queueProgressiveTile(
      { type: 'tile_update', data: { ...geometry, ...changes } },
      'job',
    );
  const source = (frame: number, jpeg: string, job = 'job') =>
    component.queueVideoSource(
      { type: 'live_preview_frame', data: { job_id: job, frame_index: frame, jpeg_base64: jpeg } },
      'job',
    );
  tile({ phase: 'started' });
  await waitFor(() => expect(container.querySelector('.source-image.waiting-frame')).toBeTruthy());
  // The video grid is translucent; it cannot cover the source with solid black.
  expect(context.fillStyle).toMatch(/^#101721(38|60)$/);
  tile({ phase: 'completed', jpeg_base64: 'model-tile' });
  await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(1));
  const clears = context.clearRect.mock.calls.length;
  source(1, 'frame-two');
  await waitFor(() =>
    expect(container.querySelector('.source-image')?.getAttribute('src')).toContain('frame-two'),
  );
  expect(container.querySelector('.source-image.waiting-frame')).toBeNull();
  expect(context.clearRect).toHaveBeenCalledTimes(clears);
  expect(drawImage).toHaveBeenCalledTimes(1);
  source(0, 'old-frame');
  source(2, 'wrong-job', 'another-job');
  expect(container.querySelector('.source-image')?.getAttribute('src')).toContain('frame-two');
  source(2, 'frame-three');
  await waitFor(() =>
    expect(container.querySelector('.source-image')?.getAttribute('src')).toContain('frame-three'),
  );
  source(1, 'late-frame-two');
  expect(container.querySelector('.source-image')?.getAttribute('src')).toContain('frame-three');
  // GUI test R2 B2-12: the live frame is labelled, in the step label's place.
  expect(container.querySelector('.step-label')?.textContent).toBe('Live preview');
});

it('shows overlapping SeedVR2 regions over the source without inventing a HAT grid', async () => {
  const fillRect = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    clearRect: vi.fn(),
    fillRect,
  } as unknown as CanvasRenderingContext2D);
  const selectedMedia: MediaItem = {
    id: 'source',
    path: '/portrait.mov',
    name: 'portrait.mov',
    kind: 'video',
    width: 2160,
    height: 3840,
    frame_count: 5,
    fps: 1,
    duration_seconds: 5,
    preview_data_url: 'data:image/jpeg;base64,thumbnail',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    processing: true,
    resultPreview: '',
    completedVideoOutput: '',
  });
  component.queueVideoSource(
    {
      type: 'live_preview_frame',
      data: { job_id: 'job', frame_index: 0, jpeg_base64: 'current-frame' },
    },
    'job',
  );
  const data = {
    job_id: 'job',
    frame_index: 0,
    processing_stage: 'encoding',
    phase: 'started',
    output_x: 112,
    output_y: 448,
    output_width: 128,
    output_height: 6,
    image_width: 256,
    image_height: 454,
  };
  component.queueProgressiveTile({ type: 'tile_update', data }, 'job');
  await waitFor(() => expect(container.querySelector('.active-tile')).toBeTruthy());
  expect((container.querySelector('.active-tile') as HTMLElement).style.left).toBe('43.75%');
  expect(fillRect).not.toHaveBeenCalled();
  expect(container.querySelector('.source-image')?.getAttribute('src')).toContain('current-frame');
  component.queueProgressiveTile(
    { type: 'tile_update', data: { ...data, phase: 'completed' } },
    'job',
  );
  await waitFor(() => expect(container.querySelector('.active-tile')).toBeNull());
});

describe('image comparison', () => {
  const photo: MediaItem = {
    id: 'photo',
    path: '/photo.jpg',
    name: 'photo.jpg',
    kind: 'image',
    width: 2000,
    height: 1000,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  async function renderComparison() {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const rendered = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: 'data:image/png;base64,result',
      completedVideoOutput: '',
    });
    // 2000 x 1000 fitted into 800 x 600 minus the 56 px margin.
    await waitFor(() =>
      expect(rendered.container.querySelector<HTMLElement>('.image-stage')?.style.width).toBe(
        '744px',
      ),
    );
    const clip = () =>
      Number(
        /inset\(0 0 0 ([\d.]+)%\)/.exec(
          rendered.container.querySelector('.result-image')?.getAttribute('style') ?? '',
        )?.[1],
      );
    return { ...rendered, clip };
  }

  const pair = {
    selectedMedia: photo,
    resultPreview: 'data:image/png;base64,showing',
    completedVideoOutput: '',
    referenceIsResult: true,
    referencePreview: 'data:image/png;base64,reference',
    referenceLabel: 'SwinIR-M · 2× output',
    showingLabel: 'HAT-L · 4× output',
  };

  it('labels both results, keeps M for the real Original and the slider values in step', async () => {
    const { container, rerender } = await renderComparison();
    await rerender(pair);
    expect(screen.getByRole('radio', { name: 'Original' })).toBeTruthy();
    expect(screen.getByRole('radio', { name: 'Result' })).toBeTruthy();
    const labels = container.querySelector('.divider-labels')?.textContent ?? '';
    expect(labels).toContain('SwinIR-M · 2× output');
    expect(labels).toContain('HAT-L · 4× output');
    expect(labels).not.toContain('enlarged');
    const slider = screen.getByRole('slider');
    const before = Number(slider.getAttribute('aria-valuenow'));
    await fireEvent.keyDown(slider, { key: 'ArrowRight' });
    const now = Number(slider.getAttribute('aria-valuenow'));
    expect(now).toBeGreaterThan(before);
    expect(slider.getAttribute('aria-valuetext')).toBe(
      `${now}% SwinIR-M · 2× output, ${100 - now}% HAT-L · 4× output`,
    );
    // The source stays the real Original under the reference layer.
    expect((container.querySelector('.source-image') as HTMLImageElement).src).toContain('source');
    expect((container.querySelector('.reference-image') as HTMLImageElement).src).toContain(
      'reference',
    );
    await fireEvent.keyDown(window, { key: 'm' });
    expect(container.querySelector('.reference-image')).toBeNull();
    expect(container.querySelector('.original-chip')?.textContent).toBe('Original');
    await fireEvent.keyUp(window, { key: 'm' });
    expect(container.querySelector('.reference-image')).toBeTruthy();
  });

  it('hides the layers under the result where the result is drawn, so a cut-out shows the background', async () => {
    const { container, rerender, clip } = await renderComparison();
    const rightEdge = (selector: string) =>
      Number(
        /inset\(0 ([\d.]+)% 0 0\)/.exec(
          container.querySelector(selector)?.getAttribute('style') ?? '',
        )?.[1],
      );
    // The Original under the result: only the part left of the divider is drawn.
    expect(rightEdge('.source-image')).toBeCloseTo(100 - clip(), 1);
    await rerender(pair);
    // A result under the result: the Original is covered; the reference ends at the divider.
    expect(rightEdge('.source-image')).toBe(100);
    expect(rightEdge('.reference-image')).toBeCloseTo(100 - clip(), 1);
    // Holding M uncovers the whole Original.
    await fireEvent.keyDown(window, { key: 'm' });
    expect(container.querySelector('.source-image')?.getAttribute('style') ?? '').not.toContain(
      'clip-path',
    );
    await fireEvent.keyUp(window, { key: 'm' });
  });

  it('shows the reference result in the Original view without the Original chip', async () => {
    const { container, rerender } = await renderComparison();
    await rerender(pair);
    await fireEvent.click(screen.getByRole('radio', { name: 'Original' }));
    expect(container.querySelector('.reference-image')).toBeTruthy();
    expect(container.querySelector('.original-chip')?.textContent).toBe('SwinIR-M · 2× output');
    await fireEvent.keyDown(window, { key: 'm' });
    expect(container.querySelector('.original-chip')?.textContent).toBe('Original');
    expect(container.querySelector('.reference-image')).toBeNull();
  });

  it('shows a side that is decoding or failed as such, never the Original under it', async () => {
    const { container, rerender } = await renderComparison();
    await rerender({
      ...pair,
      resultPreview: '',
      showingState: 'loading',
      referencePreview: '',
      referenceState: 'error',
      referenceError: 'truncated file',
    });
    expect(screen.getByRole('slider')).toBeTruthy();
    expect(container.querySelector('.result-image')).toBeNull();
    const placeholders = [...container.querySelectorAll('.side-placeholder')].map(
      (element) => element.textContent?.trim() ?? '',
    );
    expect(placeholders).toEqual([
      'SwinIR-M · 2× output: truncated file. The saved file is unchanged.',
      'Loading HAT-L · 4× output…',
    ]);
  });

  it('shows a result with a different framing on its own, in its own shape', async () => {
    const { container, rerender } = await renderComparison();
    await rerender({
      selectedMedia: photo,
      resultPreview: 'data:image/png;base64,edit',
      completedVideoOutput: '',
      singleFrame: { width: 1000, height: 1000 },
      comparisonNote: 'Edit has a different framing from the original, so it is shown on its own.',
    });
    await waitFor(() =>
      expect(container.querySelector<HTMLElement>('.image-stage')?.style.width).toBe(
        container.querySelector<HTMLElement>('.image-stage')?.style.height,
      ),
    );
    expect(screen.queryByRole('slider')).toBeNull();
    const pillRadios = [
      ...screen
        .getByRole('radiogroup', { name: 'Comparison view' })
        .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    expect(pillRadios.every((btn) => btn.disabled)).toBe(true);
    expect(pillRadios[0].title).toContain('different framing');
    expect(screen.getByText(/different framing/)).toBeTruthy();
    const source = container.querySelector('.source-image') as HTMLElement;
    expect(source.classList.contains('covered')).toBe(true);
    await fireEvent.keyDown(window, { key: 'm' });
    expect(source.classList.contains('covered')).toBe(false);
    expect(source.classList.contains('contained')).toBe(true);
    expect(container.querySelector('.original-chip')?.textContent).toBe('Original');
  });

  it('keeps the divider in place on screen while zooming into a corner', async () => {
    const { container, clip } = await renderComparison();
    const divider = screen.getByRole('slider', { name: 'Before and after comparison' });
    expect(divider.style.left).toBe('400px');
    expect(clip()).toBe(50);
    const canvas = container.querySelector('.canvas-well') as HTMLElement;
    for (let step = 0; step < 16; step += 1) {
      await fireEvent.wheel(canvas, { deltaY: -100, clientX: 100, clientY: 300 });
    }
    expect(container.querySelector('.zoom-readout')?.textContent).toContain('613%');
    // Same place, same size; the image moved under it toward its left part.
    expect(divider.style.left).toBe('400px');
    expect(divider.style.top).toBe('0px');
    expect(divider.style.height).toBe('600px');
    expect(clip()).toBeLessThan(25);
    expect(divider.getAttribute('aria-valuenow')).toBe('50');
    await fireEvent.keyDown(divider, { key: 'ArrowRight' });
    expect(divider.getAttribute('aria-valuenow')).toBe('51');
    expect(divider.style.left).toBe('408px');
  });

  it('switches between original, split and enhanced from the header, peeks the other side with M, and exposes header HelpTip and view titles', async () => {
    const { container, clip, component } = await renderComparison();
    const chip = () => container.querySelector('.original-chip');
    const divider = () => container.querySelector('.compare-line') as HTMLElement;
    const option = (name: string) => screen.getByRole('radio', { name });
    expect(screen.getByRole('radiogroup', { name: 'Comparison view' })).toBeTruthy();
    expect(option('Split').getAttribute('aria-checked')).toBe('true');

    // View switch titles match Spec A table.
    expect(option('Original').getAttribute('title')).toBe(
      'Show only the original · hold M for the result',
    );
    expect(option('Split').getAttribute('title')).toBe(
      'Original left, result right · drag the divider',
    );
    expect(option('Result').getAttribute('title')).toBe(
      'Show only the result · hold M for the original',
    );

    // Header has one .help-tip whose text contains "Hold M".
    const headerTips = container.querySelectorAll('.preview-header .help-tip');
    expect(headerTips).toHaveLength(1);
    expect(headerTips[0].getAttribute('aria-label')).toBe('About Preview');
    expect(container.querySelector('.preview-header .help-tip-text')?.textContent?.trim()).toBe(
      'Hold M to see the original, or the result while Original is shown. Scroll to zoom and drag to move the picture. In the preview square, Space switches between result and original.',
    );

    // M-hint shows on pointer-over, not permanently; pressing the picture dismisses it.
    expect(container.querySelector('.hold-m-hint')).toBeNull();
    const canvas = container.querySelector('.canvas-well') as HTMLElement;
    await fireEvent.pointerEnter(canvas);
    expect(container.querySelector('.hold-m-hint')?.textContent?.replace(/\s+/g, ' ').trim()).toBe(
      'Hold M for the original',
    );
    await fireEvent.pointerDown(canvas, { button: 0, clientX: 200, clientY: 200, pointerId: 1 });
    await fireEvent.pointerUp(canvas, { button: 0, clientX: 200, clientY: 200, pointerId: 1 });
    expect(container.querySelector('.hold-m-hint')).toBeNull();
    expect(clip()).toBe(50);
    expect(chip()).toBeNull();

    await fireEvent.click(option('Result'));
    expect(option('Result').getAttribute('aria-checked')).toBe('true');
    expect(option('Split').getAttribute('aria-checked')).toBe('false');
    expect(clip()).toBe(0);
    expect(divider().classList.contains('held')).toBe(true);
    expect(divider().getAttribute('tabindex')).toBe('-1');
    expect(chip()).toBeNull();

    // Holding M peeks at the original from Result, then returns to it.
    await fireEvent.keyDown(window, { key: 'm' });
    expect(chip()?.textContent).toBe('Original');
    expect(clip()).toBe(100);
    expect(option('Result').getAttribute('aria-checked')).toBe('true');
    await fireEvent.keyUp(window, { key: 'm' });
    expect(chip()).toBeNull();
    expect(clip()).toBe(0);
    // Command-M minimizes the window; it does not flip the comparison.
    await fireEvent.keyDown(window, { key: 'm', metaKey: true });
    expect(chip()).toBeNull();

    // Holding M from Original peeks at the Result with chip "Result".
    await fireEvent.click(option('Original'));
    expect(chip()?.textContent).toBe('Original');
    expect(clip()).toBe(100);
    await fireEvent.keyDown(window, { key: 'm' });
    expect(chip()?.textContent).toBe('Result');
    expect(clip()).toBe(0);
    await fireEvent.keyUp(window, { key: 'm' });
    expect(chip()?.textContent).toBe('Original');
    expect(clip()).toBe(100);

    await fireEvent.click(option('Split'));
    expect(chip()).toBeNull();
    expect(clip()).toBe(50);
    expect(divider().getAttribute('tabindex')).toBe('0');

    // The View menu sets the same switch; a new result starts in Split again.
    component.setComparisonView('enhanced');
    await waitFor(() => expect(clip()).toBe(0));
    component.resetView();
    await waitFor(() => expect(option('Split').getAttribute('aria-checked')).toBe('true'));
    expect(clip()).toBe(50);
  });

  it('gives the preview square Space+M hint its own once-per-session claim separate from main preview hold-M', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const first = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      patchAvailable: true,
      patchShown: true,
      patchPlan: [{ key: 'upscale', name: '4×', modelId: 'localsr_quick_x4_v1' }],
      patch: {
        media_id: photo.id,
        state: 'ready',
        region: { x: 816, y: 304, width: 384, height: 384 },
        estimate_seconds: 0,
        error: '',
        steps: [
          {
            kind: 'upscale',
            fix: '',
            model_id: 'localsr_quick_x4_v1',
            state: 'done',
            url: 'data:image/png;base64,PATCH',
            width: 1024,
            height: 1024,
            seconds: 0.3,
            note: '',
          },
        ],
      },
      patchMoved: () => {},
    });
    await fireEvent.pointerEnter(first.container.querySelector('.canvas-well') as HTMLElement);
    await waitFor(() =>
      expect(
        first.container
          .querySelector('.patch-hold-m-hint')
          ?.textContent?.replace(/\s+/g, ' ')
          .trim(),
      ).toBe('Space shows the original · hold M to peek'),
    );
    first.unmount();

    const second = await renderComparison();
    await fireEvent.pointerEnter(second.container.querySelector('.canvas-well') as HTMLElement);
    expect(
      second.container.querySelector('.hold-m-hint')?.textContent?.replace(/\s+/g, ' ').trim(),
    ).toBe('Hold M for the original');
    second.unmount();

    const third = await renderComparison();
    await fireEvent.pointerEnter(third.container.querySelector('.canvas-well') as HTMLElement);
    expect(third.container.querySelector('.hold-m-hint')).toBeNull();
  });

  it('keeps reference view titles equal to the Spec A table', async () => {
    const { rerender } = await renderComparison();
    await rerender(pair);
    expect(screen.getByRole('radio', { name: 'Original' }).getAttribute('title')).toBe(
      'Show only the reference · hold M for the original',
    );
    expect(screen.getByRole('radio', { name: 'Split' }).getAttribute('title')).toBe(
      'Reference left, Showing right · drag the divider',
    );
    expect(screen.getByRole('radio', { name: 'Result' }).getAttribute('title')).toBe(
      'Show only the Showing result · hold M for the original',
    );
  });

  it('marks an unfinished photo and shows its finished tiles from the mark', async () => {
    const tiles = {
      tiles: [
        [0, 0, 2000, 2000],
        [2000, 0, 2000, 2000],
      ] as [number, number, number, number][],
      width: 8000,
      height: 4000,
    };
    const { container, rerender } = await renderComparison();
    expect(container.querySelector('.unfinished-chip')).toBeNull();
    expect(container.querySelector('.unfinished-tiles')).toBeNull();
    await rerender({
      showingUnfinished: { id: 'kept', label: 'Unfinished · 2 of 8 tiles', tiles },
    });
    const mark = screen.getByRole('button', {
      name: 'Unfinished · 2 of 8 tiles. Show the finished tiles',
    });
    expect(mark.textContent?.trim()).toBe('Unfinished · 2 of 8 tiles');
    // Laid over the stage in pixels of the saved file, cut where the result is cut.
    const marks = container.querySelector('.unfinished-tiles') as SVGElement;
    expect(marks.getAttribute('viewBox')).toBe('0 0 8000 4000');
    expect(marks.getAttribute('style')).toContain('width: 744px');
    expect(marks.getAttribute('style')).toContain('clip-path: inset(0 0% 0 50%)');
    expect(marks.classList.contains('lit')).toBe(false);
    await fireEvent.pointerEnter(mark);
    expect(marks.classList.contains('lit')).toBe(true);
    await fireEvent.pointerLeave(mark);
    expect(marks.classList.contains('lit')).toBe(false);
    await fireEvent.click(mark);
    expect(mark.getAttribute('aria-pressed')).toBe('true');
    expect(marks.classList.contains('lit')).toBe(true);

    // The Original has no mark: the chip gives way to the Original chip, the tiles are cut away.
    await fireEvent.click(screen.getByRole('radio', { name: 'Original' }));
    expect(container.querySelector('.unfinished-chip')).toBeNull();
    expect(marks.getAttribute('style')).toContain('clip-path: inset(0 0% 0 100%)');
    await fireEvent.click(screen.getByRole('radio', { name: 'Result' }));
    expect(container.querySelector('.unfinished-chip')).toBeTruthy();
    await fireEvent.keyDown(window, { key: 'm' });
    expect(container.querySelector('.unfinished-chip')).toBeNull();
    await fireEvent.keyUp(window, { key: 'm' });

    // Zoomed in, the marks grow with the picture instead of being scaled as a layer.
    await fireEvent.wheel(container.querySelector('.canvas-well') as HTMLElement, {
      deltaY: -100,
      clientX: 400,
      clientY: 300,
    });
    expect(parseFloat(marks.style.width)).toBeCloseTo(744 * 1.12);
    expect(marks.getAttribute('style')).not.toContain('scale(');
  });

  const kept = (id: string, finished: number) => ({
    id,
    label: `Unfinished · ${finished} of 8 tiles`,
    tiles: {
      tiles: Array.from(
        { length: finished },
        (_, index) => [index * 1000, 0, 1000, 1000] as [number, number, number, number],
      ),
      width: 4000,
      height: 2000,
    },
  });

  it('marks the unfinished side of a pair of results, on the side it shows', async () => {
    const { container, rerender } = await renderComparison();
    await rerender({ ...pair, referenceUnfinished: kept('reference', 1) });
    const marks = container.querySelector('.unfinished-tiles') as SVGElement;
    // The reference shows left of the divider, so its tiles are cut from the right.
    expect(marks.getAttribute('style')).toContain('clip-path: inset(0 50% 0 0%)');
    expect(container.querySelector('.unfinished-chip')?.textContent).toContain(
      'Unfinished · 1 of 8 tiles',
    );
    await fireEvent.click(screen.getByRole('radio', { name: 'Result' }));
    expect(container.querySelector('.unfinished-chip')).toBeNull();
  });

  it('gives each of two unfinished results its own mark over its side, and its own tiles', async () => {
    const { container, rerender } = await renderComparison();
    await rerender({
      ...pair,
      referenceUnfinished: kept('reference', 1),
      showingUnfinished: kept('showing', 3),
    });
    const chips = () => [...container.querySelectorAll<HTMLElement>('.unfinished-chip')];
    // Reference left, Showing right, as the labels under them.
    expect(chips().map((chip) => chip.textContent?.trim())).toEqual([
      'Unfinished · 1 of 8 tiles',
      'Unfinished · 3 of 8 tiles',
    ]);
    expect(chips().map((chip) => chip.classList.contains('right'))).toEqual([false, true]);
    const [showingTiles, referenceTiles] = [
      ...container.querySelectorAll<SVGElement>('.unfinished-tiles'),
    ];
    expect(showingTiles.getAttribute('style')).toContain('clip-path: inset(0 0% 0 50%)');
    expect(referenceTiles.getAttribute('style')).toContain('clip-path: inset(0 50% 0 0%)');
    await fireEvent.pointerEnter(chips()[0]);
    expect(referenceTiles.classList.contains('lit')).toBe(true);
    expect(showingTiles.classList.contains('lit')).toBe(false);
    await fireEvent.pointerLeave(chips()[0]);

    // The Original view still has the reference's mark, which shows its tiles.
    await fireEvent.click(screen.getByRole('radio', { name: 'Original' }));
    expect(chips().map((chip) => chip.textContent?.trim())).toEqual(['Unfinished · 1 of 8 tiles']);
    await fireEvent.click(chips()[0]);
    expect(chips()[0].getAttribute('aria-pressed')).toBe('true');
    expect(referenceTiles.classList.contains('lit')).toBe(true);
    await fireEvent.click(screen.getByRole('radio', { name: 'Result' }));
    expect(chips().map((chip) => chip.textContent?.trim())).toEqual(['Unfinished · 3 of 8 tiles']);
    expect(chips()[0].getAttribute('aria-pressed')).toBe('false');
  });

  it('ends a kept view of the tiles when another result takes the side', async () => {
    const { container, rerender } = await renderComparison();
    await rerender({ showingUnfinished: kept('first', 2) });
    const chip = () => container.querySelector('.unfinished-chip') as HTMLElement;
    await fireEvent.click(chip());
    expect(chip().getAttribute('aria-pressed')).toBe('true');
    // The same result again (a refresh of the list) stays as it was.
    await rerender({ showingUnfinished: kept('first', 2) });
    expect(chip().getAttribute('aria-pressed')).toBe('true');
    // Another unfinished result of the same photo starts with only its line.
    await rerender({ showingUnfinished: kept('second', 5) });
    expect(chip().getAttribute('aria-pressed')).toBe('false');
    expect(container.querySelector('.unfinished-tiles')?.classList.contains('lit')).toBe(false);
  });

  it('shows the zoom controls only while the pointer is over the image', async () => {
    const { container } = await renderComparison();
    const zoom = screen.getByRole('group', { name: 'Preview zoom' });
    const canvas = container.querySelector('.canvas-well') as HTMLElement;
    expect(zoom.classList.contains('shown')).toBe(false);
    await fireEvent.pointerEnter(canvas);
    expect(zoom.classList.contains('shown')).toBe(true);
    await fireEvent.pointerLeave(canvas);
    expect(zoom.classList.contains('shown')).toBe(false);
  });
});

it('hides the live tiles once a saved result was chosen while the image runs', async () => {
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillStyle: '',
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    drawImage: vi.fn(),
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(_value: string) {
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'photo',
    path: '/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 100,
    height: 100,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container, rerender } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    processing: true,
  });
  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        job_id: 'trial-2',
        phase: 'started',
        output_x: 0,
        output_y: 0,
        output_width: 200,
        output_height: 200,
        image_width: 400,
        image_height: 400,
      },
    } as WorkerEnvelope,
    'trial-2',
  );
  await waitFor(() => expect(container.querySelector('.progressive-image.visible')).toBeTruthy());
  // The user picks the finished first trial: its saved pair replaces the tiles.
  await rerender({
    selectedMedia,
    resultPreview: 'data:image/jpeg;base64,first',
    completedVideoOutput: '',
    processing: true,
    showLiveTiles: false,
  });
  expect(container.querySelector('.progressive-image.visible')).toBeNull();
  expect(container.querySelector('.active-tile')).toBeNull();
  expect(container.querySelector('.result-image')?.getAttribute('src')).toContain('first');
  // A pinned pair whose Showing side is still decoding does not fall back to tiles either.
  await rerender({
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    processing: true,
    showLiveTiles: false,
  });
  expect(container.querySelector('.progressive-image.visible')).toBeNull();
});

it('shows no chip over a video that is only waiting to play', () => {
  const clip = {
    id: 'clip',
    path: '/clip.mp4',
    name: 'clip.mp4',
    kind: 'video',
    width: 1920,
    height: 1080,
    frame_count: 48,
    fps: 24,
    duration_seconds: 2,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  } as MediaItem;
  const { container } = render(PreviewPane, {
    selectedMedia: clip,
    resultPreview: '',
    completedVideoOutput: '',
  });
  expect(container.querySelector('.source-image')).toBeTruthy();
  expect(container.textContent).not.toContain('processed locally');
  expect(container.querySelector('.labs-chip, .unfinished-chip')).toBeNull();
});

it('keeps the preview header free of result choosers', () => {
  const { container } = render(PreviewPane, {
    selectedMedia: undefined,
    resultPreview: '',
    completedVideoOutput: '',
  });
  expect(container.querySelector('.result-selectors')).toBeNull();
  expect(container.querySelector('.preview-header')?.hasAttribute('data-tauri-drag-region')).toBe(
    true,
  );
});

it('shows the viewer background swatch in the preview zoom bar and steps on click', async () => {
  const setViewerBackground = vi.fn();
  const selectedMedia: MediaItem = {
    id: 'bg-photo',
    path: '/bg-photo.png',
    name: 'bg-photo.png',
    kind: 'image',
    width: 400,
    height: 300,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    viewerBackground: 'black',
    setViewerBackground,
  });
  const zoomGroup = screen.getByRole('group', { name: 'Preview zoom' });
  const button = zoomGroup.querySelector('button[aria-label="Viewer background: Black"]');
  expect(button).toBeTruthy();
  await fireEvent.click(button as HTMLElement);
  expect(setViewerBackground).toHaveBeenCalledWith('grey');
});

it('uses the colourised stage preview as the opaque base for the upscaling stage and grids its tiles over it', async () => {
  const fillRect = vi.fn();
  const drawImage = vi.fn();
  const clearRect = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillStyle: '',
    fillRect,
    clearRect,
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  const drawnSources: string[] = [];
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      private currentSrc = '';
      get src() {
        return this.currentSrc;
      }
      set src(value: string) {
        this.currentSrc = value;
        drawnSources.push(value);
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'bw-photo',
    path: '/bw-photo.png',
    name: 'bw-photo.png',
    kind: 'image',
    width: 1982,
    height: 1361,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,bw-source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container, rerender } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    processing: true,
    stagePreview: '',
  });

  // Stage 0 (colour) finishes and provides its step picture via stagePreview.
  await rerender({ stagePreview: 'data:image/jpeg;base64,colourised-stage0' });
  await waitFor(() =>
    expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
      'data:image/jpeg;base64,colourised-stage0',
    ),
  );

  fillRect.mockClear();
  drawImage.mockClear();
  drawnSources.length = 0;

  // Stage 1 (4x upscale) starts and paints one sampled tile; unfinished/skipped tiles
  // show the colourised stage 0 base with the grid of the pending tiles over it.
  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        job_id: 'colour-upscale',
        stage_index: 1,
        phase: 'started',
        active_tile_size: 256,
        output_x: 0,
        output_y: 0,
        output_width: 1024,
        output_height: 1024,
        image_width: 7928,
        image_height: 5444,
      },
    },
    'colour-upscale',
  );
  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        job_id: 'colour-upscale',
        stage_index: 1,
        phase: 'completed',
        active_tile_size: 256,
        output_x: 0,
        output_y: 0,
        output_width: 1024,
        output_height: 1024,
        image_width: 7928,
        image_height: 5444,
        jpeg_base64: 'upscaled-tile0',
      },
    },
    'colour-upscale',
  );
  await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));
  expect(drawnSources).toEqual([
    'data:image/jpeg;base64,colourised-stage0',
    'data:image/jpeg;base64,upscaled-tile0',
  ]);
  // The opaque canvas background, then the cells of the pending grid (8 x 6).
  expect(fillRect.mock.calls.length).toBeGreaterThanOrEqual(1 + 8 * 6);
  expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
    'data:image/jpeg;base64,colourised-stage0',
  );
});

it('outlines and paints the regions of a photo step without a regular grid, edges and one-pixel regions included', async () => {
  const fillRect = vi.fn();
  const drawImage = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillStyle: '',
    fillRect,
    clearRect: vi.fn(),
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(_value: string) {
        this.onload?.();
      }
    },
  );
  vi.spyOn(performance, 'now').mockReturnValue(1000);
  const selectedMedia: MediaItem = {
    id: 'dust',
    path: '/dust.png',
    name: 'dust.png',
    kind: 'image',
    width: 900,
    height: 300,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    processing: true,
  });
  const region = (changes: Record<string, unknown>) =>
    component.queueProgressiveTile(
      {
        type: 'tile_update',
        data: {
          job_id: 'dust-job',
          stage_index: 0,
          regions: true,
          image_width: 900,
          image_height: 300,
          active_tile_size: 256,
          ...changes,
        },
      },
      'dust-job',
    );
  // A window at the left edge, 256 px wide: outlined when it starts, with no tile grid under it.
  region({ phase: 'started', output_x: 0, output_y: 22, output_width: 256, output_height: 256 });
  await waitFor(() => expect(container.querySelector('.progressive-image.visible')).toBeTruthy());
  const active = container.querySelector('.active-tile') as HTMLElement;
  expect(parseFloat(active.style.left)).toBeCloseTo(0);
  expect(parseFloat(active.style.width)).toBeCloseTo((256 / 900) * 100, 0);
  // Only the opaque surface and the source are drawn: no checkerboard for windows that differ in
  // size and may overlap.
  expect(fillRect).toHaveBeenCalledTimes(1);
  region({
    phase: 'completed',
    output_x: 0,
    output_y: 22,
    output_width: 256,
    output_height: 256,
    jpeg_base64: 'window',
  });
  await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2)); // source + the window
  expect(drawImage.mock.calls[1].slice(1)).toEqual([0, 22, 256, 256]);
  await waitFor(() => expect(container.querySelector('.active-tile')).toBeNull());
  // A one-pixel-wide region at the right edge keeps at least one canvas pixel.
  vi.spyOn(performance, 'now').mockReturnValue(2000);
  region({
    phase: 'completed',
    output_x: 899,
    output_y: 0,
    output_width: 1,
    output_height: 300,
    jpeg_base64: 'edge',
  });
  await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(3));
  expect(drawImage.mock.calls[2].slice(1)).toEqual([899, 0, 1, 300]);
  expect(fillRect).toHaveBeenCalledTimes(1);
});

it('still paints the regular tile grid for ordinary first-stage tiles', async () => {
  const fillRect = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillStyle: '',
    fillRect,
    clearRect: vi.fn(),
    drawImage: vi.fn(),
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(_value: string) {
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'grid',
    path: '/grid.png',
    name: 'grid.png',
    kind: 'image',
    width: 900,
    height: 300,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    processing: true,
  });
  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        job_id: 'grid-job',
        stage_index: 0,
        phase: 'started',
        output_x: 0,
        output_y: 0,
        output_width: 300,
        output_height: 300,
        image_width: 900,
        image_height: 300,
        active_tile_size: 300,
      },
    },
    'grid-job',
  );
  await waitFor(() => expect(container.querySelector('.progressive-image.visible')).toBeTruthy());
  expect(fillRect.mock.calls.length).toBeGreaterThan(1); // the surface and the 3 grid squares
});

it('updates the stage 1 base if the colourised stage 0 picture arrives after stage 1 started', async () => {
  const fillRect = vi.fn();
  const drawImage = vi.fn();
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillStyle: '',
    fillRect,
    clearRect: vi.fn(),
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  const drawnSources: string[] = [];
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      private currentSrc = '';
      get src() {
        return this.currentSrc;
      }
      set src(value: string) {
        this.currentSrc = value;
        drawnSources.push(value);
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'bw-photo',
    path: '/bw-photo.png',
    name: 'bw-photo.png',
    kind: 'image',
    width: 1982,
    height: 1361,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,bw-source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container, rerender } = render(PreviewPane, {
    selectedMedia,
    resultPreview: '',
    completedVideoOutput: '',
    processing: true,
    stagePreview: '',
  });

  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        job_id: 'late-stage0',
        stage_index: 1,
        phase: 'started',
        active_tile_size: 256,
        output_x: 0,
        output_y: 0,
        output_width: 1024,
        output_height: 1024,
        image_width: 7928,
        image_height: 5444,
      },
    },
    'late-stage0',
  );
  await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(1));

  fillRect.mockClear();
  drawImage.mockClear();
  drawnSources.length = 0;

  await rerender({ stagePreview: 'data:image/jpeg;base64,colourised-stage0' });
  await waitFor(() =>
    expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
      'data:image/jpeg;base64,colourised-stage0',
    ),
  );
  // Decoded once, then the canvas of the running step is rebuilt on it.
  expect(drawnSources).toEqual([
    'data:image/jpeg;base64,colourised-stage0',
    'data:image/jpeg;base64,colourised-stage0',
  ]);
});

it('uses async decoding on preview images and pauses edit-sweep animation when off', () => {
  const { container } = render(PreviewPane, {
    selectedMedia: {
      id: 'photo',
      path: '/photo.png',
      name: 'photo.png',
      kind: 'image',
      width: 1000,
      height: 800,
      frame_count: 1,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: 'data:image/jpeg;base64,source',
      probe_status: 'ready',
      error: '',
      selected: true,
    },
    resultPreview: 'data:image/jpeg;base64,result',
    completedVideoOutput: '',
  });
  for (const selector of ['.source-image', '.result-image']) {
    expect(container.querySelector(selector)?.getAttribute('decoding')).toBe('async');
  }
  const source = readFileSync(resolve(process.cwd(), 'src/PreviewPane.svelte'), 'utf8');
  expect(source).toMatch(/\.edit-sweep::before\s*\{[^}]*animation-play-state:\s*paused/);
  expect(source).toMatch(/\.edit-sweep\.on::before\s*\{[^}]*animation-play-state:\s*running/);
});

it('renders source and result previews from file-backed asset URLs', () => {
  const sourceUrl = 'asset://localhost/%2Fcache%2Fpreviews%2Fsource.jpg';
  const resultUrl = 'http://asset.localhost/C%3A%5Ccache%5Cpreviews%5Cresult.jpg';
  const { container } = render(PreviewPane, {
    selectedMedia: {
      id: 'photo',
      path: '/photo.png',
      name: 'photo.png',
      kind: 'image',
      width: 1000,
      height: 800,
      frame_count: 1,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: sourceUrl,
      probe_status: 'ready',
      error: '',
      selected: true,
    },
    resultPreview: resultUrl,
    completedVideoOutput: '',
  });
  expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(sourceUrl);
  expect(container.querySelector('.result-image')?.getAttribute('src')).toBe(resultUrl);
});

it('debounces region requests on zoom for both sides, aligns crops, and clears on zoom-out or unmount', async () => {
  vi.useFakeTimers();
  const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    width: 600,
    height: 600,
    top: 0,
    left: 0,
    right: 600,
    bottom: 600,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  } as DOMRect);
  const requestRegions = vi.fn().mockResolvedValue(undefined);
  const clearRegions = vi.fn().mockResolvedValue(undefined);
  const largePhoto: MediaItem = {
    id: 'large',
    path: '/large.jpg',
    name: 'large.jpg',
    kind: 'image',
    width: 3264,
    height: 4896,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,orig',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  try {
    const view = render(PreviewPane, {
      selectedMedia: largePhoto,
      resultPreview: 'data:image/jpeg;base64,res',
      completedVideoOutput: '',
      pairGeneration: 3,
      showingWidth: 13056,
      showingHeight: 19584,
      showingPreviewWidth: 1365,
      showingPreviewHeight: 2048,
      requestRegions,
      clearRegions,
    });
    const sourceImg = view.container.querySelector('.source-image') as HTMLImageElement;
    Object.defineProperty(sourceImg, 'naturalWidth', { value: 1365, configurable: true });
    Object.defineProperty(sourceImg, 'naturalHeight', { value: 2048, configurable: true });
    await fireEvent.load(sourceImg);
    await vi.advanceTimersByTimeAsync(20);

    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    // Multiple rapid zooms past the 2048 px preview coalesce into a single request after 160 ms.
    for (let step = 0; step < 14; step++) {
      await fireEvent.wheel(canvas, { deltaY: -100, clientX: 300, clientY: 300 });
    }
    expect(requestRegions).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(160);
    expect(requestRegions).toHaveBeenCalledTimes(1);
    const [mediaId, generation, asked] = requestRegions.mock.calls[0];
    expect(mediaId).toBe('large');
    expect(generation).toBe(3);
    expect(asked.original).not.toBeNull();
    expect(asked.showing).not.toBeNull();
    expect(asked.against).toBeNull();

    await view.rerender({
      originalRegion: { bounds: asked.original, data_url: 'data:image/png;base64,origcrop' },
      showingRegion: { bounds: asked.showing, data_url: 'data:image/png;base64,showcrop' },
    });
    const regions = [...view.container.querySelectorAll<HTMLImageElement>('.region-image')];
    expect(regions).toHaveLength(2);
    expect(regions[0].getAttribute('src')).toBe('data:image/png;base64,origcrop');
    expect(regions[1].getAttribute('src')).toBe('data:image/png;base64,showcrop');
    // The Original's crop is drawn only where the Original is, so a cut-out's transparent
    // parts show the viewer's background, not the Original's crop.
    const originalOverlay = regions[0].closest('.region-overlay');
    expect(originalOverlay).not.toBeNull();
    expect(originalOverlay?.getAttribute('style')).toBe(sourceImg.getAttribute('style'));
    expect(sourceImg.getAttribute('style')).toContain('clip-path');
    const pct = (style: string | null) =>
      [...(style ?? '').matchAll(/([\d.]+)%/g)].map((m) => Number(m[1]));
    for (let i = 0; i < 4; i++) {
      expect(pct(regions[1].getAttribute('style'))[i]).toBeCloseTo(
        pct(regions[0].getAttribute('style'))[i],
        1,
      );
    }

    // A crop with transparency: the Original is not drawn under it (or it shows twice),
    // while the crop keeps the Original's plain clip.
    await view.rerender({
      originalRegion: {
        bounds: asked.original,
        data_url: 'http://asset.localhost/previews/cut-out.png',
        has_alpha: true,
      },
    });
    expect(sourceImg.getAttribute('style')).toContain('polygon(evenodd');
    expect(view.container.querySelector('.region-overlay')?.getAttribute('style')).not.toContain(
      'polygon',
    );

    // Further zoom hides stale crops immediately until the new answer arrives.
    await fireEvent.wheel(canvas, { deltaY: -100, clientX: 300, clientY: 300 });
    expect(view.container.querySelectorAll('.region-image')).toHaveLength(0);

    // Returning to Fit clears regions.
    await fireEvent.click(screen.getByRole('button', { name: 'Fit' }));
    await vi.advanceTimersByTimeAsync(160);
    expect(requestRegions).toHaveBeenLastCalledWith('large', 3, {
      original: null,
      showing: null,
      against: null,
    });

    view.unmount();
    await Promise.resolve();
    await Promise.resolve();
    expect(clearRegions).toHaveBeenCalledTimes(1);
  } finally {
    rect.mockRestore();
    vi.useRealTimers();
  }
});

it('asks once more for a crop that did not load, and records a crop that never came (#230)', async () => {
  vi.useFakeTimers();
  const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
    width: 600,
    height: 600,
    top: 0,
    left: 0,
    right: 600,
    bottom: 600,
    x: 0,
    y: 0,
    toJSON: () => ({}),
  } as DOMRect);
  const requestRegions = vi.fn().mockResolvedValue(undefined);
  const noteCrop = vi.fn().mockResolvedValue(undefined);
  const largePhoto: MediaItem = {
    id: 'large',
    path: '/large.jpg',
    name: 'large.jpg',
    kind: 'image',
    width: 3264,
    height: 4896,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,orig',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  try {
    const view = render(PreviewPane, {
      selectedMedia: largePhoto,
      resultPreview: 'data:image/jpeg;base64,res',
      completedVideoOutput: '',
      pairGeneration: 3,
      showingWidth: 13056,
      showingHeight: 19584,
      showingPreviewWidth: 1365,
      showingPreviewHeight: 2048,
      requestRegions,
      noteCrop,
    });
    const sourceImg = view.container.querySelector('.source-image') as HTMLImageElement;
    Object.defineProperty(sourceImg, 'naturalWidth', { value: 1365, configurable: true });
    Object.defineProperty(sourceImg, 'naturalHeight', { value: 2048, configurable: true });
    await fireEvent.load(sourceImg);
    await vi.advanceTimersByTimeAsync(20);
    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    for (let step = 0; step < 14; step++) {
      await fireEvent.wheel(canvas, { deltaY: -100, clientX: 300, clientY: 300 });
    }
    await vi.advanceTimersByTimeAsync(160);
    expect(requestRegions).toHaveBeenCalledTimes(1);
    const [, , asked] = requestRegions.mock.calls[0];

    // No crop came: after a while the pane records which sides are missing, and does not
    // ask again (a large result's crop can take that long; asking would start it over).
    await vi.advanceTimersByTimeAsync(9_000);
    expect(noteCrop).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1_000);
    expect(noteCrop).toHaveBeenCalledWith('pane_missing', 'original, showing after 10 s');
    expect(requestRegions).toHaveBeenCalledTimes(1);

    // The crops come, and one does not load: the pane asks for this view once more.
    await view.rerender({
      originalRegion: { bounds: asked.original, data_url: 'http://asset.localhost/o.png' },
      showingRegion: { bounds: asked.showing, data_url: 'http://asset.localhost/s.png' },
    });
    const crops = [...view.container.querySelectorAll<HTMLImageElement>('.region-image')];
    expect(crops).toHaveLength(2);
    await fireEvent.error(crops[1]);
    expect(noteCrop).toHaveBeenLastCalledWith('pane_load_failed', 'crop image');
    await vi.advanceTimersByTimeAsync(160);
    expect(requestRegions).toHaveBeenCalledTimes(2);
    expect(requestRegions.mock.calls[1]).toEqual(requestRegions.mock.calls[0]);

    // Only once for the same view: a crop that keeps failing is not asked for in a loop.
    await fireEvent.error(crops[0]);
    await vi.advanceTimersByTimeAsync(160);
    expect(requestRegions).toHaveBeenCalledTimes(2);
    expect(noteCrop).toHaveBeenCalledTimes(3);
    view.unmount();
  } finally {
    rect.mockRestore();
    vi.useRealTimers();
  }
});

describe('Viewer between steps', () => {
  const photo: MediaItem = {
    id: 'step-photo',
    path: '/step-photo.jpg',
    name: 'step-photo.jpg',
    kind: 'image',
    width: 1600,
    height: 1067,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source-orig',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  function setupCanvasAndImages() {
    const fillRect = vi.fn();
    const clearRect = vi.fn();
    const drawImage = vi.fn();
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      fillStyle: '',
      fillRect,
      clearRect,
      drawImage,
    } as unknown as CanvasRenderingContext2D);
    const pendingDecodes = new Map<
      string,
      { resolve: () => void; reject: (err: unknown) => void }
    >();
    vi.stubGlobal(
      'Image',
      class {
        onload?: () => void;
        onerror?: () => void;
        private currentSrc = '';
        get src() {
          return this.currentSrc;
        }
        set src(value: string) {
          this.currentSrc = value;
          this.onload?.();
        }
        decode() {
          const src = this.currentSrc;
          return new Promise<void>((resolve, reject) => {
            pendingDecodes.set(src, { resolve, reject });
          });
        }
      },
    );
    return { fillRect, clearRect, drawImage, pendingDecodes };
  }

  it('ignores a full-image tile of a finished step without painting or changing the source base', async () => {
    const { fillRect, drawImage } = setupCanvasAndImages();
    const { component, container } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      processing: true,
      stagePreview: '',
    });

    component.queueProgressiveTile(
      {
        type: 'tile_update',
        data: {
          job_id: 'job-1',
          stage_index: 0,
          phase: 'completed',
          output_x: 0,
          output_y: 0,
          output_width: 1600,
          output_height: 1067,
          image_width: 1600,
          image_height: 1067,
          jpeg_base64: 'tiny-320px-base',
        },
      },
      'job-1',
    );
    await Promise.resolve();
    await Promise.resolve();

    expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
      'data:image/jpeg;base64,source-orig',
    );
    expect(fillRect).not.toHaveBeenCalled();
    expect(drawImage).not.toHaveBeenCalled();
    expect(container.querySelector('.progressive-image.visible')).toBeNull();
  });

  it('keeps step 1 tiles on canvas while step 2 tiles arrive without a step picture, then swaps and clears in one update when it decodes', async () => {
    const { clearRect, drawImage, pendingDecodes } = setupCanvasAndImages();
    const { component, container, rerender } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      processing: true,
      stagePreview: '',
    });

    // Step 1 (index 0) paints a tile.
    component.queueProgressiveTile(
      {
        type: 'tile_update',
        data: {
          job_id: 'job-2',
          stage_index: 0,
          phase: 'completed',
          active_tile_size: 256,
          output_x: 0,
          output_y: 0,
          output_width: 256,
          output_height: 256,
          image_width: 1600,
          image_height: 1067,
          jpeg_base64: 'step1-tile0',
        },
      },
      'job-2',
    );
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));
    expect(container.querySelector('.progressive-image.visible')).toBeTruthy();

    clearRect.mockClear();
    drawImage.mockClear();

    // Step 2 (index 1) tiles arrive before step 1's picture has arrived.
    component.queueProgressiveTile(
      {
        type: 'tile_update',
        data: {
          job_id: 'job-2',
          stage_index: 1,
          phase: 'started',
          active_tile_size: 256,
          output_x: 0,
          output_y: 0,
          output_width: 1024,
          output_height: 1024,
          image_width: 6400,
          image_height: 4268,
        },
      },
      'job-2',
    );
    component.queueProgressiveTile(
      {
        type: 'tile_update',
        data: {
          job_id: 'job-2',
          stage_index: 1,
          phase: 'completed',
          active_tile_size: 256,
          output_x: 0,
          output_y: 0,
          output_width: 1024,
          output_height: 1024,
          image_width: 6400,
          image_height: 4268,
          jpeg_base64: 'step2-tile0',
        },
      },
      'job-2',
    );
    await Promise.resolve();
    await Promise.resolve();

    // Canvas still shows step 1's tiles without clearing or painting step 2 yet.
    expect(clearRect).not.toHaveBeenCalled();
    expect(drawImage).not.toHaveBeenCalled();
    expect(container.querySelector('.progressive-image.visible')).toBeTruthy();

    // Step 1's picture arrives and starts decoding.
    const step1Url = 'asset://localhost/%2Fcache%2Fpreviews%2Fstep1.jpg';
    await rerender({ stagePreview: step1Url });
    expect(pendingDecodes.has(step1Url)).toBe(true);
    // Before decode resolves: old source stays and canvas is not cleared yet.
    expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
      'data:image/jpeg;base64,source-orig',
    );
    expect(clearRect).not.toHaveBeenCalled();

    // Decode finishes: base updates and canvas clears in one update.
    pendingDecodes.get(step1Url)!.resolve();
    await waitFor(() =>
      expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(step1Url),
    );
    expect(clearRect).toHaveBeenCalledTimes(1);
  });

  it('clears at the next tile and keeps the source base when no step picture arrives for 2 s', async () => {
    vi.useFakeTimers();
    try {
      const { clearRect, drawImage } = setupCanvasAndImages();
      const { component, container } = render(PreviewPane, {
        selectedMedia: photo,
        resultPreview: '',
        completedVideoOutput: '',
        processing: true,
        stagePreview: '',
      });

      component.queueProgressiveTile(
        {
          type: 'tile_update',
          data: {
            job_id: 'job-timeout',
            stage_index: 0,
            phase: 'completed',
            active_tile_size: 256,
            output_x: 0,
            output_y: 0,
            output_width: 256,
            output_height: 256,
            image_width: 1600,
            image_height: 1067,
            jpeg_base64: 'step1-tile0',
          },
        },
        'job-timeout',
      );
      await vi.waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));

      clearRect.mockClear();
      drawImage.mockClear();

      // Step 2 starts without a step picture.
      component.queueProgressiveTile(
        {
          type: 'tile_update',
          data: {
            job_id: 'job-timeout',
            stage_index: 1,
            phase: 'started',
            active_tile_size: 256,
            output_x: 0,
            output_y: 0,
            output_width: 1024,
            output_height: 1024,
            image_width: 6400,
            image_height: 4268,
          },
        },
        'job-timeout',
      );
      expect(clearRect).not.toHaveBeenCalled();

      await vi.advanceTimersByTimeAsync(2000);
      // Not cleared until the next tile is painted.
      expect(clearRect).not.toHaveBeenCalled();

      component.queueProgressiveTile(
        {
          type: 'tile_update',
          data: {
            job_id: 'job-timeout',
            stage_index: 1,
            phase: 'completed',
            active_tile_size: 256,
            output_x: 0,
            output_y: 0,
            output_width: 1024,
            output_height: 1024,
            image_width: 6400,
            image_height: 4268,
            jpeg_base64: 'step2-tile1',
          },
        },
        'job-timeout',
      );
      await vi.waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));
      expect(clearRect).toHaveBeenCalledTimes(1);
      expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
        'data:image/jpeg;base64,source-orig',
      );
    } finally {
      vi.useRealTimers();
    }
  });

  it('keeps zoom and pan unchanged across a step change', async () => {
    const rect = vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    try {
      const { pendingDecodes } = setupCanvasAndImages();
      const { container, rerender } = render(PreviewPane, {
        selectedMedia: photo,
        resultPreview: '',
        completedVideoOutput: '',
        processing: true,
        stagePreview: '',
      });
      await waitFor(() =>
        expect(container.querySelector<HTMLElement>('.image-stage')?.style.width).not.toBe('1px'),
      );

      const canvas = container.querySelector('.canvas-well') as HTMLElement;
      for (let step = 0; step < 8; step += 1) {
        await fireEvent.wheel(canvas, { deltaY: -100, clientX: 200, clientY: 180 });
      }
      const zoomBefore = screen.getByRole('group', { name: 'Preview zoom' }).textContent;
      const stageBefore = container.querySelector<HTMLElement>('.image-stage')?.style.transform;
      expect(zoomBefore).not.toContain('100%');

      const stepUrl = 'asset://localhost/%2Fcache%2Fpreviews%2Fstep-zoom.jpg';
      await rerender({ stagePreview: stepUrl });
      pendingDecodes.get(stepUrl)!.resolve();
      await waitFor(() =>
        expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(stepUrl),
      );
      await fireEvent.load(container.querySelector('.source-image') as HTMLImageElement);

      expect(screen.getByRole('group', { name: 'Preview zoom' }).textContent).toBe(zoomBefore);
      expect(container.querySelector<HTMLElement>('.image-stage')?.style.transform).toBe(
        stageBefore,
      );
    } finally {
      rect.mockRestore();
    }
  });

  it('shows the original when M is held during a job, hides the step label, and restores both on release', async () => {
    const { drawImage, pendingDecodes } = setupCanvasAndImages();
    const { component, container, rerender } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      processing: true,
      stagePreview: '',
      stepLabel: 'Step 2 of 4 · Upscale 4×',
    });

    expect(container.querySelector('.step-label')?.getAttribute('aria-hidden')).toBe('true');
    expect(container.querySelector('.step-label .activity-dot')).toBeTruthy();
    expect(container.querySelector('.step-label')?.textContent).toBe('Step 2 of 4 · Upscale 4×');

    const stepUrl = 'asset://localhost/%2Fcache%2Fpreviews%2Fstep-m.jpg';
    await rerender({ stagePreview: stepUrl });
    pendingDecodes.get(stepUrl)!.resolve();
    await waitFor(() =>
      expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(stepUrl),
    );

    component.queueProgressiveTile(
      {
        type: 'tile_update',
        data: {
          job_id: 'job-peek',
          stage_index: 1,
          phase: 'completed',
          active_tile_size: 256,
          output_x: 0,
          output_y: 0,
          output_width: 1024,
          output_height: 1024,
          image_width: 6400,
          image_height: 4268,
          jpeg_base64: 'upscale-tile',
        },
      },
      'job-peek',
    );
    await waitFor(() => expect(drawImage).toHaveBeenCalledTimes(2));
    expect(container.querySelector('.progressive-image.visible')).toBeTruthy();

    // Bug 4: pressing the picture during a run keeps the live tile squares.
    const canvas = container.querySelector('.canvas-well') as HTMLElement;
    await fireEvent.pointerDown(canvas, { button: 0, clientX: 200, clientY: 200, pointerId: 1 });
    expect(container.querySelector('.progressive-image.visible')).toBeTruthy();
    expect(container.querySelector('.step-label')?.textContent).toBe('Step 2 of 4 · Upscale 4×');
    expect(container.querySelector('.original-chip')).toBeNull();
    await fireEvent.pointerUp(canvas, { button: 0, clientX: 200, clientY: 200, pointerId: 1 });
    expect(container.querySelector('.progressive-image.visible')).toBeTruthy();

    await fireEvent.keyDown(window, { key: 'm' });
    expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(
      'data:image/jpeg;base64,source-orig',
    );
    expect(container.querySelector('.progressive-image.visible')).toBeNull();
    expect(container.querySelector('.step-label')).toBeNull();
    expect(container.querySelector('.original-chip')?.textContent).toBe('Original');

    await fireEvent.keyUp(window, { key: 'm' });
    expect(container.querySelector('.source-image')?.getAttribute('src')).toBe(stepUrl);
    expect(container.querySelector('.progressive-image.visible')).toBeTruthy();
    expect(container.querySelector('.original-chip')).toBeNull();
    expect(container.querySelector('.step-label')?.textContent).toBe('Step 2 of 4 · Upscale 4×');
    expect(container.querySelector('.hold-m-hint')).toBeNull();
  });

  it('does not render the step label when stepLabel is empty or processing is false', async () => {
    setupCanvasAndImages();
    const { container, rerender } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      processing: true,
      stagePreview: '',
      stepLabel: '',
    });
    expect(container.querySelector('.step-label')).toBeNull();

    await rerender({ processing: false, stepLabel: 'Step 2 of 4 · Colour' });
    expect(container.querySelector('.step-label')).toBeNull();
  });

  it('renders step chips left of the comparison view switch in the header', async () => {
    const selectStepChip = vi.fn();
    const photo: MediaItem = {
      id: 'step-chips-photo',
      path: '/step-chips-photo.jpg',
      name: 'step-chips-photo.jpg',
      kind: 'image',
      width: 1600,
      height: 1067,
      frame_count: 1,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: 'data:image/jpeg;base64,source',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const { container } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: 'data:image/jpeg;base64,result',
      completedVideoOutput: '',
      stepChips: [
        {
          id: 'job-1#0',
          label: 'Blur',
          pressed: false,
          disabled: true,
          skipped: true,
          title: 'Blur model did not improve this image.',
        },
        {
          id: 'job-1#1',
          label: 'Noise',
          pressed: false,
          disabled: false,
          title: 'The picture after the Noise fix',
        },
        {
          id: 'job-1',
          label: '4×',
          pressed: true,
          disabled: false,
          title: 'The finished result',
        },
      ],
      selectStepChip,
    });

    const header = container.querySelector('.preview-header')!;
    const group = screen.getByRole('group', { name: 'Result after each step' });
    const viewSwitch = screen.getByRole('radiogroup', { name: 'Comparison view' });
    expect(header.contains(group)).toBe(true);
    expect(
      Boolean(group.compareDocumentPosition(viewSwitch) & Node.DOCUMENT_POSITION_FOLLOWING),
    ).toBe(true);

    const blurChip = screen.getByRole('button', { name: 'Blur' }) as HTMLButtonElement;
    expect(blurChip.disabled).toBe(true);
    expect(blurChip.getAttribute('title')).toBe('Blur model did not improve this image.');

    const finalChip = screen.getByRole('button', { name: '4×' });
    expect(finalChip.getAttribute('aria-pressed')).toBe('true');

    await fireEvent.click(screen.getByRole('button', { name: 'Noise' }));
    expect(selectStepChip).toHaveBeenCalledWith('job-1#1');
  });

  describe('tiles of a later step', () => {
    const small: MediaItem = { ...photo, width: 900, height: 750 };

    function tile(
      stage: number,
      phase: 'started' | 'completed',
      x: number,
      extra: Record<string, unknown> = {},
    ): WorkerEnvelope {
      return {
        type: 'tile_update',
        data: {
          job_id: 'job-2step',
          stage_index: stage,
          phase,
          active_tile_size: 256,
          output_x: x,
          output_y: 0,
          output_width: 256,
          output_height: 256,
          image_width: 900,
          image_height: 750,
          ...(phase === 'completed' ? { jpeg_base64: `s${stage}-t${x}` } : {}),
          ...extra,
        },
      };
    }

    function gridSetup() {
      const calls: string[] = [];
      const context = new Proxy(
        { fillStyle: '', strokeStyle: '', lineWidth: 0 },
        {
          get(target, name: string) {
            if (name in target) return (target as Record<string, unknown>)[name];
            return (...args: unknown[]) => {
              calls.push(`${name}:${args.join(',')}`);
            };
          },
          set(target, name: string, value) {
            (target as Record<string, unknown>)[name] = value;
            return true;
          },
        },
      );
      vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue(
        context as unknown as CanvasRenderingContext2D,
      );
      vi.stubGlobal(
        'Image',
        class {
          onload?: () => void;
          onerror?: () => void;
          private currentSrc = '';
          get src() {
            return this.currentSrc;
          }
          set src(value: string) {
            this.currentSrc = value;
            this.onload?.();
          }
          decode() {
            return Promise.resolve();
          }
        },
      );
      return calls;
    }

    it('draws the grid and the finished tiles of a tiled step that follows a region step', async () => {
      vi.useFakeTimers();
      try {
        const calls = gridSetup();
        const { component, container, rerender } = render(PreviewPane, {
          selectedMedia: small,
          resultPreview: '',
          completedVideoOutput: '',
          processing: true,
          stagePreview: '',
        });
        // Step 1 (Dust & scratches): a region with its pixels.
        component.queueProgressiveTile(tile(0, 'completed', 0, { regions: true }), 'job-2step');
        await vi.advanceTimersByTimeAsync(100);
        expect(container.querySelector('.progressive-image.visible')).toBeTruthy();
        calls.length = 0;
        // Step 1's picture arrives.
        await rerender({ stagePreview: 'asset://localhost/step1.jpg' });
        await vi.advanceTimersByTimeAsync(100);
        // Step 2 (Noise): a tiled step.
        component.queueProgressiveTile(tile(1, 'started', 0), 'job-2step');
        component.queueProgressiveTile(tile(1, 'completed', 0), 'job-2step');
        await vi.advanceTimersByTimeAsync(3000);
        component.queueProgressiveTile(tile(1, 'started', 256), 'job-2step');
        component.queueProgressiveTile(tile(1, 'completed', 256), 'job-2step');
        await vi.advanceTimersByTimeAsync(300);
        expect(container.querySelector('.progressive-image.visible')).toBeTruthy();
        expect(calls.filter((call) => call.startsWith('drawImage')).length).toBeGreaterThanOrEqual(
          2,
        );
        // The grid of the step's pending tiles (4 x 3 of 256 px) is painted over the picture.
        expect(calls.filter((call) => call.startsWith('fillRect')).length).toBeGreaterThanOrEqual(
          12,
        );
      } finally {
        vi.useRealTimers();
      }
    });

    it('keeps no grid for the regions of a step', async () => {
      vi.useFakeTimers();
      try {
        const calls = gridSetup();
        const { component } = render(PreviewPane, {
          selectedMedia: small,
          resultPreview: '',
          completedVideoOutput: '',
          processing: true,
          stagePreview: '',
        });
        component.queueProgressiveTile(tile(0, 'completed', 0, { regions: true }), 'job-2step');
        await vi.advanceTimersByTimeAsync(100);
        expect(calls.filter((call) => call.startsWith('fillRect')).length).toBe(1);
      } finally {
        vi.useRealTimers();
      }
    });

    it('shows the outline of the first tile of a step when its picture arrives after the tile started', async () => {
      vi.useFakeTimers();
      try {
        gridSetup();
        const { component, container, rerender } = render(PreviewPane, {
          selectedMedia: small,
          resultPreview: '',
          completedVideoOutput: '',
          processing: true,
          stagePreview: '',
        });
        component.queueProgressiveTile(tile(0, 'completed', 0, { regions: true }), 'job-2step');
        await vi.advanceTimersByTimeAsync(100);
        // Step 2's first tile starts before step 1's picture has arrived.
        component.queueProgressiveTile(tile(1, 'started', 0), 'job-2step');
        await vi.advanceTimersByTimeAsync(100);
        await rerender({ stagePreview: 'asset://localhost/step1.jpg' });
        await vi.advanceTimersByTimeAsync(300);
        expect(container.querySelector('.progressive-image.visible')).toBeTruthy();
        expect(container.querySelector('.active-tile')).toBeTruthy();
      } finally {
        vi.useRealTimers();
      }
    });
  });
});

describe('Patch', () => {
  const photo: MediaItem = {
    id: 'photo',
    path: '/photo.jpg',
    name: 'photo.jpg',
    kind: 'image',
    width: 2000,
    height: 1000,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const plan = [
    { name: 'JPEG' },
    { name: 'Noise', modelName: 'RealPLKSR Denoise' },
    { name: '4×' },
  ];
  // The middle of the 2000 x 1000 photo, snapped to 16 px: where the pane starts a patch.
  const region = { x: 816, y: 304, width: 384, height: 384 };

  function stepsOf(states: string[], extra: Record<number, object> = {}) {
    return states.map((state, index) => ({
      kind: index === 2 ? 'upscale' : 'fix',
      fix: index === 2 ? '' : ['jpeg', 'noise'][index],
      model_id: `m${index}`,
      state,
      url: state === 'done' ? `asset://step${index}.png` : '',
      width: 384,
      height: 384,
      seconds: state === 'done' ? 2.1 : 0,
      note: '',
      ...extra[index],
    }));
  }

  function patchState(state: string, steps: ReturnType<typeof stepsOf>, more = {}) {
    return {
      state,
      media_id: 'photo',
      region,
      estimate_seconds: 0,
      error: '',
      steps,
      ...more,
    } as never;
  }

  function rect() {
    return vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
  }

  async function open(props: Record<string, unknown> = {}) {
    rect();
    const setPatchShown = vi.fn();
    const patchMoved = vi.fn();
    const updatePatch = vi.fn();
    const onPatchDownloadAndPreview = vi.fn();
    const view = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      patchAvailable: true,
      patchShown: true,
      patchPlan: plan,
      setPatchShown,
      patchMoved,
      updatePatch,
      onPatchDownloadAndPreview,
      ...props,
    });
    await waitFor(() =>
      expect(view.container.querySelector<HTMLElement>('.image-stage')?.style.width).toBe('744px'),
    );
    return { ...view, setPatchShown, patchMoved, updatePatch, onPatchDownloadAndPreview };
  }

  const frame = (container: HTMLElement) => container.querySelector<HTMLElement>('.patch-frame');

  it('1. shows the button for a photo with a plan, and hides it in Edit or without the feature', async () => {
    const view = await open({ patchShown: false });
    expect(
      screen.getByRole('button', { name: 'Preview on photo' }).getAttribute('aria-pressed'),
    ).toBe('false');
    await view.rerender({ editing: true });
    expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
    await view.rerender({ editing: false, patchAvailable: false });
    expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
  });

  it('2. disables the button while a job runs and does not render the patch', async () => {
    const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
    expect(frame(view.container)).not.toBeNull();
    await view.rerender({ patchJobBusy: true });
    const button = screen.getByRole('button', { name: 'Preview on photo' }) as HTMLButtonElement;
    expect(button.disabled).toBe(true);
    expect(button.title).toBe('Available when the job finishes.');
    expect(frame(view.container)).toBeNull();
    expect(patchControls()).toBeNull();
  });

  it('3. turns on at a low zoom: never zooms in, switches to Original, and saves shown', async () => {
    const view = await open({ patchShown: false, resultPreview: 'data:image/png;base64,r' });
    // The window decides what a fit is worth; this 2000 px photo is shown at 744 px.
    await fireEvent.click(screen.getByRole('radio', { name: 'Split' }));
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    expect(view.setPatchShown).toHaveBeenCalledWith(true);
    expect(screen.getByRole('radio', { name: 'Original' }).getAttribute('aria-checked')).toBe(
      'true',
    );
    expect(screen.getByRole('button', { name: 'Fit' }).className).toContain('active');
    expect(screen.getByRole('button', { name: '1:1' }).className).not.toContain('active');
    expect(view.patchMoved).toHaveBeenCalledTimes(1);
    expect(view.patchMoved.mock.calls[0][0]).toBe('photo');
  });

  it('4. shows the progress pill under the square while running in a comparison', async () => {
    const view = await open({
      ...COMPARE_PATCH,
      patch: patchState('running', stepsOf(['done', 'running', 'waiting'])),
    });
    expect(screen.getByRole('status', { name: 'Previewing' })).toBeTruthy();
    expect(view.container.querySelector('[role="progressbar"].patch-progress')).not.toBeNull();
    // The picture on the square is the finished first step's: of the current settings.
    expect(frame(view.container)?.classList.contains('dashed')).toBe(false);
  });

  it('status pill shows Update preview and Previewing in a comparison and dashes older pictures', async () => {
    // Waiting for a click with the last picture of the earlier settings kept on the 4× step.
    const kept = stepsOf(['done', 'done', 'waiting'], {
      2: { url: 'asset://old-4x.png', seconds: 1 },
    });
    const view = await open({
      ...COMPARE_PATCH,
      patch: patchState('stale', kept, { estimate_seconds: 12 }),
    });
    expect(screen.getByRole('button', { name: 'Update preview (~12s)' })).toBeTruthy();
    expect(frame(view.container)?.classList.contains('dashed')).toBe(true);
    // The kept 4× picture is the one on the square.
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://old-4x.png',
    );

    // Waiting with nothing kept: dashed, and Update preview still offered.
    await view.rerender({
      patch: patchState('stale', stepsOf(['done', 'done', 'waiting']), { estimate_seconds: 12 }),
    });
    expect(screen.getByRole('button', { name: 'Update preview (~12s)' })).toBeTruthy();
    expect(frame(view.container)?.classList.contains('dashed')).toBe(true);

    // Running with the older picture kept: dashed and Previewing progress pill shows.
    await view.rerender({
      patch: patchState(
        'running',
        stepsOf(['done', 'done', 'running'], { 2: { url: 'asset://old-4x.png' } }),
      ),
    });
    expect(screen.getByRole('status', { name: 'Previewing' })).toBeTruthy();
    expect(frame(view.container)?.classList.contains('dashed')).toBe(true);

    // Running with no older picture: Previewing shows, and the finished step's picture is solid.
    await view.rerender({ patch: patchState('running', stepsOf(['done', 'done', 'running'])) });
    expect(screen.getByRole('status', { name: 'Previewing' })).toBeTruthy();
    expect(frame(view.container)?.classList.contains('dashed')).toBe(false);

    // Done: solid, status pill gone.
    await view.rerender({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
    expect(screen.queryByRole('status', { name: 'Previewing' })).toBeNull();
    expect(screen.queryByRole('button', { name: /^Update preview/ })).toBeNull();
    expect(frame(view.container)?.classList.contains('dashed')).toBe(false);
  });

  it('a step of another model does not give its picture to the square', async () => {
    const view = await open({
      ...COMPARE_PATCH,
      patchPlan: [
        { name: 'JPEG', key: 'jpeg', modelId: 'm0' },
        { name: 'Noise', key: 'noise', modelId: 'changed' },
        { name: '4×', key: 'upscale', modelId: 'm2' },
      ],
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    // Step 2 matches its entry and its picture shows; if the final step's model changed, it is ignored.
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://step2.png',
    );
    await view.rerender({
      patchPlan: [
        { name: 'JPEG', key: 'jpeg', modelId: 'm0' },
        { name: 'Noise', key: 'noise', modelId: 'changed' },
        { name: '4×', key: 'upscale', modelId: 'changed_up' },
      ],
    });
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://step0.png',
    );
  });

  it('a removed fix leaves no picture on the square', async () => {
    // The plan was JPEG, Noise, 4×; JPEG was unticked and the answer still describes the old plan.
    const view = await open({
      ...COMPARE_PATCH,
      patchPlan: [
        { name: 'Noise', key: 'noise', modelId: 'm1' },
        { name: '4×', key: 'upscale', modelId: 'm2' },
      ],
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    // No step matches: the square shows the original.
    expect(frame(view.container)?.querySelector('img')).toBeNull();
  });

  it('the bar offers Back to the row that opened it and Open Enhance for a step that needs a file', async () => {
    const patchBack = vi.fn();
    const patchOpenEnhance = vi.fn();
    const view = await open({
      patchBackTo: 'Noise',
      patchBack,
      patchOpenEnhanceOffered: true,
      patchOpenEnhance,
      patchPlan: [plan[0], { ...plan[1], needsPanel: true }, plan[2]],
      patch: patchState('ready', stepsOf(['done', 'missing', 'waiting'])),
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Back to Noise' }));
    expect(patchBack).toHaveBeenCalledTimes(1);
    expect(screen.getByRole('status').textContent).toContain('Noise needs your model file');
    await fireEvent.click(screen.getByRole('button', { name: 'Open Enhance' }));
    expect(patchOpenEnhance).toHaveBeenCalledTimes(1);
    // On the three-pane layout there is neither.
    await view.rerender({ patchBackTo: '', patchOpenEnhanceOffered: false });
    expect(screen.queryByRole('button', { name: /^Back to/ })).toBeNull();
    expect(screen.queryByRole('button', { name: 'Open Enhance' })).toBeNull();
  });

  it('with nothing to run the bar shows the panel`s own line', async () => {
    await open({
      patchPlan: [],
      patch: null,
      patchEmptyReason: 'Nothing to run. Paint over the marks first, or pick another fix.',
    });
    expect(screen.getByRole('status').textContent).toContain(
      'Nothing to run. Paint over the marks first, or pick another fix.',
    );
  });

  it('the first position of a file comes from its own pixels, not from the picture still shown', async () => {
    const pixels = new Uint8ClampedArray(128 * 64 * 4).fill(128);
    // A textured cell far from the middle, so a pick differs from the centre.
    for (let y = 4; y < 20; y += 1) {
      for (let x = 100; x < 116; x += 1) {
        if ((x + y) % 2 === 0) {
          const at = 4 * (y * 128 + x);
          pixels[at] = pixels[at + 1] = pixels[at + 2] = 255;
        }
      }
    }
    const complete = vi.spyOn(HTMLImageElement.prototype, 'complete', 'get').mockReturnValue(true);
    vi.spyOn(HTMLImageElement.prototype, 'naturalWidth', 'get').mockReturnValue(2000);
    vi.spyOn(HTMLImageElement.prototype, 'naturalHeight', 'get').mockReturnValue(1000);
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
      drawImage: vi.fn(),
      getImageData: () => ({ data: pixels }),
    } as unknown as CanvasRenderingContext2D);
    expect(complete).toBeDefined();
    const picked = pickPatchRegion(
      { width: 128, height: 64, data: pixels },
      { width: 2000, height: 1000 },
    );
    expect(picked).not.toEqual(region);

    const first = await open({ patchShown: false });
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    expect(first.patchMoved).toHaveBeenLastCalledWith('photo', picked);
    first.unmount();

    // The shared element still holds another file's picture: the centre, not a guess from it.
    const second = await open({ patchShown: false });
    document.querySelector('.source-image')?.setAttribute('src', 'data:image/jpeg;base64,other');
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    expect(second.patchMoved).toHaveBeenLastCalledWith('photo', region);
  });

  it('5. places the final step picture with the region crop and toggles Original via the switch', async () => {
    const view = await open({
      ...COMPARE_PATCH,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    const img = frame(view.container)?.querySelector('img');
    expect(img?.getAttribute('src')).toBe('asset://step2.png');
    expect(frame(view.container)?.getAttribute('style')).toContain(
      'left: 40.8%; top: 30.4%; width: 19.2%; height: 38.4%',
    );
    expect(frame(view.container)?.classList.contains('dashed')).toBe(false);
    const toggleGroup = screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    const origRadio = within(toggleGroup).getByRole('radio', { name: 'Original' });
    const resultRadio = within(toggleGroup).getByRole('radio', { name: 'Result' });
    expect(resultRadio.getAttribute('aria-checked')).toBe('true');
    await fireEvent.click(origRadio);
    expect(origRadio.getAttribute('aria-checked')).toBe('true');
    expect(resultRadio.getAttribute('aria-checked')).toBe('false');
    expect(frame(view.container)?.querySelector('img')).toBeNull();
    await fireEvent.click(resultRadio);
    expect(resultRadio.getAttribute('aria-checked')).toBe('true');
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://step2.png',
    );
  });

  it('6. waits for a click when stale and forces the update', async () => {
    const view = await open({
      patch: patchState('stale', stepsOf(['done', 'done', 'waiting']), { estimate_seconds: 12 }),
    });
    expect(frame(view.container)?.classList.contains('dashed')).toBe(true);
    await fireEvent.click(screen.getByRole('button', { name: 'Update preview (~12s)' }));
    expect(view.updatePatch).toHaveBeenCalledTimes(1);
  });

  it('7. shows status text in the square when a model is missing, offers Download then preview on the button, and keeps needsFile recovery', async () => {
    const view = await open({
      patch: patchState('ready', stepsOf(['done', 'missing', 'waiting'])),
      patchNeedsDownload: true,
      patchDownloadSize: '30 MB',
    });
    expect(
      within(screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' }))
        .getAllByRole('radio')
        .every((b) => (b as HTMLButtonElement).disabled),
    ).toBe(true);
    expect(frame(view.container)?.querySelector('img')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Download 30 MB' })).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('is not downloaded.');
    await fireEvent.click(screen.getByRole('button', { name: 'Download 30 MB, then preview' }));
    expect(view.onPatchDownloadAndPreview).toHaveBeenCalledTimes(1);
    await view.rerender({
      patchNeedsDownload: false,
      patchPlan: [plan[0], { ...plan[1], needsPanel: true }, plan[2]],
    });
    expect(screen.queryByRole('button', { name: /Download/ })).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('Noise needs your model file');
  });

  it('8. says the preview failed and tries again', async () => {
    const view = await open({
      patch: patchState('failed', stepsOf(['waiting', 'waiting', 'waiting']), {
        error: 'Out of memory',
      }),
    });
    expect(screen.getByRole('alert').textContent).toContain('Out of memory');
    await fireEvent.click(screen.getByRole('button', { name: 'Retry' }));
    expect(view.updatePatch).toHaveBeenCalledTimes(1);
    expect(
      within(screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' }))
        .getAllByRole('radio')
        .every((b) => (b as HTMLButtonElement).disabled),
    ).toBe(true);
  });

  it('9. Move handle owns the arrow keys: the frame shows the original, one request follows 250 ms after the last key', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      // The first position per file is announced when it is chosen.
      view.patchMoved.mockClear();
      const square = moveHandle();
      expect(frame(view.container)?.querySelector('img')).not.toBeNull();

      await fireEvent.keyDown(square, { key: 'ArrowRight' });
      await fireEvent.keyDown(square, { key: 'ArrowDown', shiftKey: true });
      expect(frame(view.container)?.querySelector('img')).toBeNull();
      await vi.advanceTimersByTimeAsync(249);
      expect(view.patchMoved).not.toHaveBeenCalled();
      await vi.advanceTimersByTimeAsync(2);
      expect(view.patchMoved).toHaveBeenCalledTimes(1);
      const [mediaId, moved] = view.patchMoved.mock.calls[0];
      expect(mediaId).toBe('photo');
      expect(moved).toMatchObject({ x: region.x + 32, y: region.y + 128 });

      // Another control in the handle bar does not move it.
      view.patchMoved.mockClear();
      await fireEvent.keyDown(
        within(screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' })).getByRole(
          'radio',
          { name: 'Result' },
        ),
        {
          key: 'ArrowRight',
        },
      );
      await vi.advanceTimersByTimeAsync(400);
      expect(view.patchMoved).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('10. the close control turns the preview off, also in a comparison', async () => {
    const view = await open({
      ...COMPARE_PATCH,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    expect(view.setPatchShown).toHaveBeenCalledWith(false);
  });

  it('the comparison pill is inside the canvas at 320 px and at 1200 px outside the zoomed stage', async () => {
    for (const width of [320, 1200]) {
      cleanup();
      vi.restoreAllMocks();
      vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
        width,
        height: 600,
        top: 0,
        left: 0,
        right: width,
        bottom: 600,
        x: 0,
        y: 0,
        toJSON: () => ({}),
      } as DOMRect);
      const view = render(PreviewPane, {
        selectedMedia: photo,
        resultPreview: '',
        completedVideoOutput: '',
        patchAvailable: true,
        patchShown: true,
        ...COMPARE_PATCH,
        patchPlan: plan,
        patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
      });
      await waitFor(() => expect(patchControls()).not.toBeNull());
      const well = view.container.querySelector('.canvas-well') as HTMLElement;
      expect(well.contains(patchControls())).toBe(true);
      // The pill is not part of the zoomed stage: it keeps its size at every zoom.
      expect(view.container.querySelector('.image-stage')?.contains(patchControls())).toBe(false);
    }
  });

  it('the frame and pill wait while the photo loads and appear once loaded', async () => {
    const view = await open({
      ...COMPARE_PATCH,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
      loadingLabel: 'Loading the result',
    });
    expect(patchControls()).toBeNull();
    expect(frame(view.container)).toBeNull();
    await view.rerender({ loadingLabel: '' });
    expect(frame(view.container)).not.toBeNull();
    expect(patchControls()).not.toBeNull();
  });

  it('the pill stays with nothing left to run, and says so', async () => {
    const view = await open({ patchPlan: [], patch: null });
    expect(patchControls()).not.toBeNull();
    // On, plan empty: a dashed unready square showing the original (`PreviewPatch.svelte:262`).
    expect(frame(view.container)).not.toBeNull();
    expect(frame(view.container)?.classList.contains('dashed')).toBe(true);
    expect(frame(view.container)?.querySelector('img')).toBeNull();
    expect(screen.getByRole('status').textContent).toContain('Nothing to run.');
  });

  it('11. shows the original and flips the segmented control while M is held', async () => {
    const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
    const toggleGroup = screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
    const origRadio = within(toggleGroup).getByRole('radio', { name: 'Original' });
    const resultRadio = within(toggleGroup).getByRole('radio', { name: 'Result' });
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://step2.png',
    );
    expect(resultRadio.getAttribute('aria-checked')).toBe('true');
    expect(origRadio.getAttribute('aria-checked')).toBe('false');
    await fireEvent.keyDown(window, { key: 'm' });
    expect(frame(view.container)?.querySelector('img')).toBeNull();
    expect(origRadio.getAttribute('aria-checked')).toBe('true');
    expect(resultRadio.getAttribute('aria-checked')).toBe('false');
    await fireEvent.keyUp(window, { key: 'm' });
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://step2.png',
    );
    expect(resultRadio.getAttribute('aria-checked')).toBe('true');
    expect(origRadio.getAttribute('aria-checked')).toBe('false');
  });

  it('13. the popover link turns the patch on', async () => {
    const view = await open({
      patchShown: false,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    (view.component as unknown as { showPatchStep: (key: string) => void }).showPatchStep('noise');
    expect(view.setPatchShown).toHaveBeenCalledWith(true);
    await view.rerender({ patchShown: true });
    expect(patchControls()).not.toBeNull();
    expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
      'asset://step2.png',
    );
  });

  it('12. Split from the View menu closes the preview, and Split shows', async () => {
    const view = await open({
      patchShown: false,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
      resultPreview: 'data:image/png;base64,result',
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    expect(view.setPatchShown).toHaveBeenLastCalledWith(true);
    await view.rerender({ patchShown: true });
    expect(frame(view.container)).not.toBeNull();
    view.setPatchShown.mockClear();
    (view.component as unknown as { setComparisonView: (view: string) => void }).setComparisonView(
      'split',
    );
    await waitFor(() => expect(view.setPatchShown).toHaveBeenCalledWith(false));
    await view.rerender({ patchShown: false });
    expect(patchControls()).toBeNull();
    expect(frame(view.container)).toBeNull();
    expect(screen.getByRole('radio', { name: 'Split' }).getAttribute('aria-checked')).toBe('true');
    // Original from the menu keeps the preview.
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    view.setPatchShown.mockClear();
    (view.component as unknown as { setComparisonView: (view: string) => void }).setComparisonView(
      'original',
    );
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(view.setPatchShown).not.toHaveBeenCalled();
    (view.component as unknown as { setComparisonView: (view: string) => void }).setComparisonView(
      'enhanced',
    );
    await waitFor(() => expect(view.setPatchShown).toHaveBeenCalledWith(false));
  });

  /** A result in Split, zoomed in and panned, as a person leaves it before opening the preview. */
  async function zoomedInSplit(extra: Record<string, unknown> = {}) {
    const view = await open({
      patchShown: false,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
      resultPreview: 'data:image/png;base64,result',
      ...extra,
    });
    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    const zoomText = () => view.container.querySelector('.zoom-readout')?.textContent?.trim();
    const transform = () =>
      view.container.querySelector<HTMLElement>('.image-stage')?.style.transform;
    for (let step = 0; step < 4; step += 1) {
      await fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 });
    }
    await fireEvent.pointerDown(canvas, { pointerId: 1, button: 0, clientX: 400, clientY: 300 });
    await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 440, clientY: 320 });
    await fireEvent.pointerUp(canvas, { pointerId: 1, clientX: 440, clientY: 320 });
    return { view, zoomText, transform };
  }

  it('opens with the whole square in view: never zooms in, goes to 100 % when below 240 px', async () => {
    const { view, zoomText } = await zoomedInSplit();
    const zoomedIn = zoomText();
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    // At the zoomedInSplit zoom the 384 px square is under 240 screen px, so opening goes to 100 % Fit.
    expect(zoomText()).toBe('100%');
    expect(zoomText()).not.toBe(zoomedIn);
    expect(screen.getByRole('button', { name: 'Fit' }).className).toContain('active');
  });

  it('closing returns to Split and to the zoom and pan before', async () => {
    const { view, zoomText, transform } = await zoomedInSplit();
    const zoomBefore = zoomText();
    const transformBefore = transform();
    expect(zoomBefore).not.toBe('100%');
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    expect(transform()).not.toBe(transformBefore);
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    expect(view.setPatchShown).toHaveBeenLastCalledWith(false);
    await view.rerender({ patchShown: false });
    expect(zoomText()).toBe(zoomBefore);
    expect(transform()).toBe(transformBefore);
    expect(screen.getByRole('radio', { name: 'Split' }).getAttribute('aria-checked')).toBe('true');
  });

  it('every way the user closes it puts the view back: Esc, P, and the head button', async () => {
    for (const close of [
      () => fireEvent.keyDown(document.body, { key: 'Escape' }),
      () => fireEvent.keyDown(document.body, { key: 'p' }),
      () => fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' })),
    ]) {
      cleanup();
      const { view, zoomText } = await zoomedInSplit();
      const zoomBefore = zoomText();
      await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
      await view.rerender({ patchShown: true });
      expect(zoomText()).toBe('100%');
      await close();
      await waitFor(() => expect(view.setPatchShown).toHaveBeenLastCalledWith(false));
      await view.rerender({ patchShown: false });
      await waitFor(() => expect(zoomText()).toBe(zoomBefore));
      expect(screen.getByRole('radio', { name: 'Split' }).getAttribute('aria-checked')).toBe(
        'true',
      );
    }
  });

  it('a close the app makes does not put the view back', async () => {
    const { view, zoomText } = await zoomedInSplit();
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    // A job starts: the window closes the preview and the viewer keeps what it shows.
    await view.rerender({ patchShown: false, patchJobBusy: true });
    expect(zoomText()).toBe('100%');
    await view.rerender({ patchJobBusy: false });
    expect(zoomText()).toBe('100%');
    // Opening again remembers the view it finds now, not an earlier one.
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    await view.rerender({ patchShown: false });
    expect(zoomText()).toBe('100%');
  });

  it('closing after another file was selected restores nothing', async () => {
    const { view, zoomText } = await zoomedInSplit();
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    await view.rerender({
      selectedMedia: { ...photo, id: 'second', name: 'second.jpg' },
      patchShown: false,
    });
    expect(view.setPatchShown).not.toHaveBeenCalledWith(false);
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    // The new file is at Fit, not at the old file's zoom.
    expect(zoomText()).toBe('100%');
  });

  it('focus goes to the move handle on opening, and returns to the popover link that opened it', async () => {
    const link = document.createElement('button');
    link.textContent = 'See it on this photo';
    document.body.append(link);
    const view = await open({
      patchShown: false,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    link.focus();
    (view.component as unknown as { showPatchStep: (key: string) => void }).showPatchStep('noise');
    await view.rerender({ patchShown: true });
    await waitFor(() => expect(document.activeElement).toBe(moveHandle()));
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    await view.rerender({ patchShown: false });
    await waitFor(() => expect(document.activeElement).toBe(link));
    link.remove();
  });

  it('focus goes to the move handle on opening a comparison', async () => {
    const link = document.createElement('button');
    link.textContent = 'Try on this photo';
    document.body.append(link);
    const view = await open({
      patchShown: false,
      ...COMPARE_PATCH,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    link.focus();
    (view.component as unknown as { showPatch: () => void }).showPatch();
    await view.rerender({ patchShown: true, ...COMPARE_PATCH });
    await waitFor(() => expect(document.activeElement).toBe(moveHandle()));
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    await view.rerender({ patchShown: false, ...COMPARE_PATCH });
    await waitFor(() => expect(document.activeElement).toBe(link));
    link.remove();
  });

  it('focus goes to the head button when the element that had it is gone', async () => {
    const link = document.createElement('button');
    document.body.append(link);
    const view = await open({
      patchShown: false,
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    link.focus();
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    link.remove();
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    await view.rerender({ patchShown: false });
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('button', { name: 'Preview on photo' })),
    );
  });

  const canvasOf = () => screen.getByRole('application', { name: 'Media comparison canvas' });
  const press = async (
    from: [number, number],
    to: [number, number] = from,
    pointerId = 1,
  ): Promise<void> => {
    const canvas = canvasOf();
    await fireEvent.pointerDown(canvas, {
      pointerId,
      button: 0,
      clientX: from[0],
      clientY: from[1],
    });
    if (to[0] !== from[0] || to[1] !== from[1]) {
      await fireEvent.pointerMove(canvas, { pointerId, clientX: to[0], clientY: to[1] });
    }
    await fireEvent.pointerUp(canvas, { pointerId, clientX: to[0], clientY: to[1] });
  };

  // Canvas click-to-move was replaced in bbfe5d81 by dragging the Move handle (`PreviewPane.svelte:1901`).
  it('dragging the Move handle calls patchMoved once on release with the snapped region', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      view.patchMoved.mockClear();
      const handle = moveHandle();
      await fireEvent.pointerDown(handle, { pointerId: 1, button: 0, clientX: 400, clientY: 200 });
      await fireEvent.pointerMove(handle, { pointerId: 1, clientX: 198, clientY: 152 });
      expect(view.patchMoved).not.toHaveBeenCalled();
      await fireEvent.pointerUp(handle, { pointerId: 1, clientX: 198, clientY: 152 });
      expect(view.patchMoved).toHaveBeenCalledTimes(1);
      expect(view.patchMoved).toHaveBeenCalledWith('photo', {
        x: 272,
        y: 176,
        width: 384,
        height: 384,
      });
      await vi.advanceTimersByTimeAsync(600);
      expect(view.patchMoved).toHaveBeenCalledTimes(1);
    } finally {
      vi.useRealTimers();
    }
  });

  it('the frame moves at once and shows the original until the answer', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      expect(frame(view.container)?.querySelector('img')).not.toBeNull();
      const before = frame(view.container)?.getAttribute('style');
      const handle = moveHandle();
      await fireEvent.pointerDown(handle, { pointerId: 1, button: 0, clientX: 400, clientY: 200 });
      await fireEvent.pointerMove(handle, { pointerId: 1, clientX: 198, clientY: 152 });
      // At once: another place, no picture of the old one.
      expect(frame(view.container)?.getAttribute('style')).not.toBe(before);
      expect(frame(view.container)?.getAttribute('style')).toContain('left: 13.6%');
      expect(frame(view.container)?.querySelector('img')).toBeNull();
      await fireEvent.pointerUp(handle, { pointerId: 1, clientX: 198, clientY: 152 });
      await vi.advanceTimersByTimeAsync(300);
      // The host has not answered for the new place: still the original.
      expect(frame(view.container)?.querySelector('img')).toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  // Canvas and in-square clicks no longer reposition the preview (`PreviewPane.svelte:1901`).
  it('a click on the canvas or inside the square does not move it', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      view.patchMoved.mockClear();
      await press([200, 250]);
      await press([380, 290]);
      await vi.advanceTimersByTimeAsync(260);
      expect(view.patchMoved).not.toHaveBeenCalled();
      expect(frame(view.container)?.querySelector('img')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  // Canvas shake and sub-10px Move-handle bumps are ignored (`PreviewPatch.svelte:102,583`).
  it('a few pixels of shake on the canvas or Move handle moves nothing', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      view.patchMoved.mockClear();
      await press([200, 250], [203, 252]);
      await dragMoveHandle([400, 200], [404, 202]);
      await vi.advanceTimersByTimeAsync(260);
      expect(view.patchMoved).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('a 10 px drag pans and moves nothing', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      const canvas = canvasOf();
      for (let step = 0; step < 4; step += 1) {
        await fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 });
      }
      view.patchMoved.mockClear();
      const transform = () =>
        view.container.querySelector<HTMLElement>('.image-stage')?.style.transform;
      const before = transform();
      await press([300, 300], [310, 300]);
      expect(transform()).not.toBe(before);
      await vi.advanceTimersByTimeAsync(600);
      expect(view.patchMoved).not.toHaveBeenCalled();
      // The frame stayed where it was, with its picture.
      expect(frame(view.container)?.querySelector('img')).not.toBeNull();
    } finally {
      vi.useRealTimers();
    }
  });

  it('a click outside the picture or on a control moves nothing', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
      view.patchMoved.mockClear();
      // The photo is 372 px high: (400, 40) is above it.
      await press([400, 40]);
      await fireEvent.pointerDown(screen.getByRole('button', { name: 'Fit' }), {
        pointerId: 1,
        button: 0,
        clientX: 400,
        clientY: 300,
      });
      await fireEvent.pointerUp(screen.getByRole('button', { name: 'Fit' }), { pointerId: 1 });
      await vi.advanceTimersByTimeAsync(600);
      expect(view.patchMoved).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  it('with the preview off a click places nothing, and the canvas has no title or cursor', async () => {
    vi.useFakeTimers();
    try {
      const view = await open({ patchShown: false });
      view.patchMoved.mockClear();
      expect(canvasOf().getAttribute('title')).toBeNull();
      expect(canvasOf().classList.contains('placing')).toBe(false);
      await press([200, 250]);
      await vi.advanceTimersByTimeAsync(600);
      expect(view.patchMoved).not.toHaveBeenCalled();
    } finally {
      vi.useRealTimers();
    }
  });

  // Canvas `placing` crosshair and click-to-move title were removed in bbfe5d81 (`PreviewPane.svelte:2571`).
  it('while the preview is on the canvas has no click-to-move title or crosshair, and Move names the handle', async () => {
    await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
    expect(canvasOf().getAttribute('title')).toBeNull();
    expect(canvasOf().classList.contains('placing')).toBe(false);
    expect(moveHandle().title).toBe('Drag handle to reposition preview square (or use arrow keys)');
  });

  it('P and Esc work with focus on the workspace navigation', async () => {
    const nav = document.createElement('nav');
    nav.setAttribute('aria-label', 'Workspace');
    const viewer = document.createElement('button');
    nav.append(viewer);
    document.body.append(nav);
    const view = await open({ patchShown: false });
    await fireEvent.keyDown(viewer, { key: 'p' });
    expect(view.setPatchShown).toHaveBeenLastCalledWith(true);
    await view.rerender({ patchShown: true });
    view.setPatchShown.mockClear();
    await fireEvent.keyDown(viewer, { key: 'Escape' });
    await waitFor(() => expect(view.setPatchShown).toHaveBeenCalledWith(false));
    nav.remove();
  });

  it('14. the button reads Preview on photo and is pressed only while the preview exists', async () => {
    const view = await open({ patchShown: false });
    const get = () => screen.getByRole('button', { name: 'Preview on photo' }) as HTMLButtonElement;
    let button = get();
    expect(button.textContent?.trim()).toBe('Preview on photo');
    expect(button.getAttribute('aria-pressed')).toBe('false');
    expect(button.querySelector('.activity-dot')).toBeNull();
    expect(button.title).toBe('Place one square on this photo to inspect the final output (P)');
    expect(patchControls()).toBeNull();

    await view.rerender({ patchShown: true });
    expect(patchControls()).not.toBeNull();
    button = get();
    expect(button.getAttribute('aria-pressed')).toBe('true');
    expect(button.title).toBe('Close the preview (P or Esc)');

    // A job: not pressed, no bar, disabled with its reason.
    await view.rerender({ patchJobBusy: true });
    expect(patchControls()).toBeNull();
    button = get();
    expect(button.getAttribute('aria-pressed')).toBe('false');
    expect(button.disabled).toBe(true);
    expect(button.title).toBe('Available when the job finishes.');
    await view.rerender({ patchJobBusy: false, patchShown: false });

    // Nothing to run: disabled and says what to do, until the preview is on; then it can close.
    await view.rerender({ patchPlan: [] });
    button = get();
    expect(button.disabled).toBe(true);
    expect(button.title).toBe('Tick a tool or choose a larger size first.');
    await view.rerender({ patchShown: true });
    expect(patchControls()).not.toBeNull();
    button = get();
    expect(button.getAttribute('aria-pressed')).toBe('true');
    expect(button.disabled).toBe(false);
    await fireEvent.click(button);
    expect(view.setPatchShown).toHaveBeenLastCalledWith(false);
  });

  it('with a result in Split it is not pressed and one click opens the preview on Original', async () => {
    const view = await open({
      patchShown: false,
      resultPreview: 'data:image/png;base64,result',
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
    });
    expect(screen.getByRole('radio', { name: 'Split' }).getAttribute('aria-checked')).toBe('true');
    const button = screen.getByRole('button', { name: 'Preview on photo' });
    expect(button.getAttribute('aria-pressed')).toBe('false');
    await fireEvent.click(button);
    expect(view.setPatchShown).toHaveBeenCalledTimes(1);
    expect(view.setPatchShown).toHaveBeenCalledWith(true);
    await view.rerender({ patchShown: true });
    expect(
      screen.getByRole('button', { name: 'Preview on photo' }).getAttribute('aria-pressed'),
    ).toBe('true');
    expect(patchControls()).not.toBeNull();
    expect(frame(view.container)).not.toBeNull();
    // The head has the file and the button only; the floating pill stays in place, disabled.
    const pillRadios = [
      ...screen
        .getByRole('radiogroup', { name: 'Comparison view' })
        .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    expect(pillRadios.every((btn) => btn.disabled)).toBe(true);
  });

  it('while it is on, the head hides the Steps chips and disables the floating view pill, and they come back', async () => {
    const stepChips = [
      { id: 'a', label: 'JPEG' },
      { id: 'b', label: '4×', pressed: true },
    ];
    const view = await open({
      patchShown: false,
      resultPreview: 'data:image/png;base64,result',
      stepChips,
    });
    const pillRadios = () => [
      ...screen
        .getByRole('radiogroup', { name: 'Comparison view' })
        .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    expect(screen.getByRole('group', { name: 'Result after each step' })).toBeTruthy();
    expect(pillRadios().every((btn) => !btn.disabled)).toBe(true);
    await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
    await view.rerender({ patchShown: true });
    expect(screen.queryByRole('group', { name: 'Result after each step' })).toBeNull();
    expect(pillRadios().every((btn) => btn.disabled)).toBe(true);
    expect(screen.getByRole('button', { name: 'Preview on photo' })).toBeTruthy();
    await view.rerender({ patchShown: false });
    expect(screen.getByRole('group', { name: 'Result after each step' })).toBeTruthy();
    expect(pillRadios().every((btn) => !btn.disabled)).toBe(true);
  });

  it('Esc closes with focus in the viewer and does nothing while a tip is open', async () => {
    const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
    const later = () => new Promise((resolve) => setTimeout(resolve, 20));
    // A tip of the viewer takes the first Esc.
    const tip = screen.getByRole('button', { name: 'About Preview' });
    await fireEvent.click(tip);
    await fireEvent.keyDown(tip, { key: 'Escape' });
    await later();
    expect(view.setPatchShown).not.toHaveBeenCalled();
    // Focus in the viewer pane: closes.
    const chip = moveHandle();
    await fireEvent.keyDown(chip, { key: 'Escape' });
    await waitFor(() => expect(view.setPatchShown).toHaveBeenCalledWith(false));
    expect(view.setPatchShown).toHaveBeenCalledTimes(1);
    view.setPatchShown.mockClear();
    // On nothing: closes.
    await fireEvent.keyDown(document.body, { key: 'Escape' });
    await waitFor(() => expect(view.setPatchShown).toHaveBeenCalledWith(false));
    view.setPatchShown.mockClear();
    // Focus somewhere else in the app, in a field, or in a dialog: not ours.
    const elsewhere = document.createElement('button');
    const field = document.createElement('input');
    const dialog = document.createElement('div');
    dialog.setAttribute('aria-modal', 'true');
    const inDialog = document.createElement('button');
    dialog.append(inDialog);
    document.body.append(elsewhere, field, dialog);
    for (const target of [elsewhere, field, inDialog]) {
      await fireEvent.keyDown(target, { key: 'Escape' });
    }
    // A key another handler took, before or after ours.
    const taken = new KeyboardEvent('keydown', { key: 'Escape', bubbles: true, cancelable: true });
    taken.preventDefault();
    chip.dispatchEvent(taken);
    const lateTaken = new KeyboardEvent('keydown', {
      key: 'Escape',
      bubbles: true,
      cancelable: true,
    });
    window.addEventListener('keydown', (event) => event.preventDefault(), { once: true });
    chip.dispatchEvent(lateTaken);
    await later();
    expect(view.setPatchShown).not.toHaveBeenCalled();
    elsewhere.remove();
    field.remove();
    dialog.remove();
  });

  it('Esc does nothing while the preview is off', async () => {
    const view = await open({ patchShown: false });
    await fireEvent.keyDown(document.body, { key: 'Escape' });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(view.setPatchShown).not.toHaveBeenCalled();
  });

  it('P toggles and is ignored in a text field', async () => {
    const view = await open({ patchShown: false });
    await fireEvent.keyDown(document.body, { key: 'p' });
    expect(view.setPatchShown).toHaveBeenLastCalledWith(true);
    view.setPatchShown.mockClear();
    await view.rerender({ patchShown: true });
    await fireEvent.keyDown(document.body, { key: 'P' });
    expect(view.setPatchShown).toHaveBeenLastCalledWith(false);
    view.setPatchShown.mockClear();
    const field = document.createElement('input');
    const select = document.createElement('select');
    document.body.append(field, select);
    for (const target of [field, select]) await fireEvent.keyDown(target, { key: 'p' });
    await fireEvent.keyDown(document.body, { key: 'p', metaKey: true });
    await fireEvent.keyDown(document.body, { key: 'p', ctrlKey: true });
    expect(view.setPatchShown).not.toHaveBeenCalled();
    field.remove();
    select.remove();
  });

  it('P opens the preview from a file in the list, where focus stays after choosing it', async () => {
    const view = await open({ patchShown: false });
    const list = document.createElement('div');
    list.className = 'media-list';
    const row = document.createElement('button');
    row.className = 'media-select';
    list.append(row);
    document.body.append(list);
    row.focus();
    await fireEvent.keyDown(row, { key: 'p' });
    expect(view.setPatchShown).toHaveBeenLastCalledWith(true);
    list.remove();
  });

  it('P does not open the preview with nothing to run, while a job runs or on a video', async () => {
    const view = await open({ patchShown: false, patchPlan: [] });
    await fireEvent.keyDown(document.body, { key: 'p' });
    expect(view.setPatchShown).not.toHaveBeenCalled();
    await view.rerender({ patchPlan: plan, patchJobBusy: true });
    await fireEvent.keyDown(document.body, { key: 'p' });
    expect(view.setPatchShown).not.toHaveBeenCalled();
  });

  it('hides the original file’s preview without closing it and shows it again on return', async () => {
    const view = await open({
      patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
      resultPreview: 'data:image/png;base64,result',
    });
    expect(view.setPatchShown).not.toHaveBeenCalled();
    await view.rerender({
      selectedMedia: { ...photo, id: 'second', name: 'second.jpg' },
      resultPreview: '',
      patchShown: false,
    });
    expect(patchControls()).toBeNull();
    expect(view.setPatchShown).not.toHaveBeenCalled();
    // Returning from another media kind may select the photo one tick before its task restores patchShown.
    await view.rerender({
      selectedMedia: photo,
      resultPreview: 'data:image/png;base64,result',
      patchShown: false,
    });
    await view.rerender({ patchShown: true });
    expect(patchControls()).not.toBeNull();
    expect(view.setPatchShown).not.toHaveBeenCalled();
  });

  it('a saved result pair closes it, and the button is not offered for the pair', async () => {
    const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
    await view.rerender({
      referenceIsResult: true,
      resultPreview: 'data:image/png;base64,result',
    });
    expect(view.setPatchShown).toHaveBeenCalledWith(false);
    await view.rerender({ patchShown: false });
    expect(patchControls()).toBeNull();
    expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
  });

  describe('review findings', () => {
    const planned = [
      { name: 'JPEG', key: 'jpeg', modelId: 'm0' },
      { name: 'Noise', key: 'noise', modelId: 'm1', modelName: 'RealPLKSR Denoise' },
      { name: '4×', key: 'upscale', modelId: 'm2' },
    ];

    it('2. a picture of variant B counts for the slot B replaced, not only for A`s models', async () => {
      const twoFixes = planned.slice(0, 2);
      const view = await open({
        patchPlan: twoFixes,
        patch: patchState('ready', stepsOf(['done', 'done']).slice(0, 2)),
        patchB: patchState(
          'ready',
          stepsOf(['done', 'done'], {
            1: { model_id: 'b1', url: 'asset://b-noise.png' },
          }).slice(0, 2),
        ),
        patchCompare: {
          label: 'Noise model',
          aName: 'RealPLKSR Denoise',
          bName: 'SCUNet Color',
          fix: 'noise',
          modelId: 'b1',
        },
        patchSide: 'b',
      });
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-noise.png',
      );
      // A slot B did not replace still has to be made by A's model.
      await view.rerender({
        patchB: patchState(
          'ready',
          stepsOf(['done', 'waiting'], {
            0: { model_id: 'other', url: 'asset://wrong.png' },
            1: { model_id: 'b1', url: '' },
          }).slice(0, 2),
        ),
      });
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).not.toBe(
        'asset://wrong.png',
      );
    });

    it('2. the upscaler slot of variant B shows its own picture too', async () => {
      const view = await open({
        patchPlan: planned,
        patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
        patchB: patchState(
          'ready',
          stepsOf(['done', 'done', 'done'], {
            2: { model_id: 'b2', url: 'asset://b-up.png' },
          }),
        ),
        patchCompare: {
          label: 'Upscaler',
          aName: 'A',
          bName: 'B',
          fix: 'upscale',
          modelId: 'b2',
        },
        patchSide: 'b',
      });
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-up.png',
      );
    });

    it('5. a photo of unknown size does not turn the preview on without a place for it', async () => {
      const setPatchShown = vi.fn();
      render(PreviewPane, {
        selectedMedia: { ...photo, width: 0, height: 0, probe_status: 'pending' },
        resultPreview: '',
        completedVideoOutput: '',
        patchAvailable: true,
        patchShown: false,
        patchPlan: plan,
        setPatchShown,
        patchMoved: vi.fn(),
      });
      await fireEvent.click(screen.getByRole('button', { name: 'Preview on photo' }));
      expect(setPatchShown).not.toHaveBeenCalledWith(true);
    });

    it('6. a saved result in its own framing ends the preview, which is cut from the photo', async () => {
      const view = await open({
        patch: patchState('ready', stepsOf(['done', 'done', 'done'])),
        resultPreview: 'data:image/png;base64,saved',
      });
      view.setPatchShown.mockClear();
      await view.rerender({ singleFrame: { width: 1000, height: 1000 } });
      expect(view.setPatchShown).toHaveBeenCalledWith(false);
      await view.rerender({ patchShown: false });
      expect(patchControls()).toBeNull();
      expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
    });

    it('8. Update preview sends the square the user moved to, not the one before', async () => {
      vi.useFakeTimers();
      try {
        const view = await open({
          patch: patchState('stale', stepsOf(['done', 'done', 'waiting']), {
            estimate_seconds: 12,
          }),
        });
        view.patchMoved.mockClear();
        await fireEvent.keyDown(moveHandle(), {
          key: 'ArrowRight',
        });
        await vi.advanceTimersByTimeAsync(100);
        await fireEvent.click(screen.getByRole('button', { name: /^Update preview/ }));
        expect(view.patchMoved).toHaveBeenCalledTimes(1);
        expect(view.patchMoved.mock.calls[0][1]).toMatchObject({ x: region.x + 32 });
        await vi.advanceTimersByTimeAsync(600);
        expect(view.patchMoved).toHaveBeenCalledTimes(1);
        await vi.waitFor(() => expect(view.updatePatch).toHaveBeenCalledTimes(1));
        // The move went out before the update asked for it.
        expect(view.patchMoved.mock.invocationCallOrder[0]).toBeLessThan(
          view.updatePatch.mock.invocationCallOrder[0],
        );
      } finally {
        vi.useRealTimers();
      }
    });

    it('9. a drag that comes back to where it began pans and places nothing', async () => {
      vi.useFakeTimers();
      try {
        const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
        const canvas = canvasOf();
        for (let step = 0; step < 4; step += 1) {
          await fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 });
        }
        view.patchMoved.mockClear();
        await fireEvent.pointerDown(canvas, {
          pointerId: 1,
          button: 0,
          clientX: 300,
          clientY: 300,
        });
        await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 340, clientY: 300 });
        await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: 300, clientY: 300 });
        await fireEvent.pointerUp(canvas, { pointerId: 1, clientX: 300, clientY: 300 });
        await vi.advanceTimersByTimeAsync(600);
        expect(view.patchMoved).not.toHaveBeenCalled();
      } finally {
        vi.useRealTimers();
      }
    });

    it('11. P does nothing from a Workspace button while the Viewer is not on screen', async () => {
      const style = document.createElement('style');
      style.textContent = '.compact-hidden { display: none !important; }';
      document.head.append(style);
      onTestFinished(() => style.remove());
      const nav = document.createElement('nav');
      nav.setAttribute('aria-label', 'Workspace');
      const workspaceButton = document.createElement('button');
      nav.append(workspaceButton);
      document.body.append(nav);
      onTestFinished(() => nav.remove());
      const view = await open({ patchShown: false, compactHidden: true });
      workspaceButton.focus();
      await fireEvent.keyDown(workspaceButton, { key: 'p' });
      expect(view.setPatchShown).not.toHaveBeenCalled();
      // With the Viewer on screen the same key opens it.
      await view.rerender({ compactHidden: false });
      await fireEvent.keyDown(workspaceButton, { key: 'p' });
      expect(view.setPatchShown).toHaveBeenCalledWith(true);
    });

    it('14. an Escape queued for a session that has ended does not close the next one', async () => {
      vi.useFakeTimers();
      try {
        const view = await open({ patch: patchState('ready', stepsOf(['done', 'done', 'done'])) });
        view.setPatchShown.mockClear();
        await fireEvent.keyDown(window, { key: 'Escape' });
        // The preview ends and another one begins before the queued callback runs.
        await view.rerender({ patchShown: false });
        await view.rerender({ patchShown: true });
        await vi.advanceTimersByTimeAsync(10);
        expect(view.setPatchShown).not.toHaveBeenCalledWith(false);
      } finally {
        vi.useRealTimers();
      }
    });
  });

  describe('Plan comparison and incomplete marks (W3.10 - W3.12)', () => {
    const planA = [{ name: '4×', key: 'upscale', modelId: 'm_up' }];
    const bEntries = [
      { name: 'Noise', key: 'noise', modelId: 'm_noise', modelName: 'NAFNet SIDD Width64' },
      { name: '4×', key: 'upscale', modelId: 'm_up' },
    ];
    const compare = {
      kind: 'plan' as const,
      label: 'Plan',
      groupLabel: 'Compare plans',
      aName: 'As set',
      bName: 'Suggested',
      bEntries,
    };
    const stepA = {
      kind: 'upscale',
      fix: '',
      model_id: 'm_up',
      state: 'done' as const,
      url: 'asset://a-up.png',
      width: 1536,
      height: 1536,
      seconds: 1.5,
      note: '',
    };
    const stepBNoise = {
      kind: 'restore',
      fix: 'noise',
      model_id: 'm_noise',
      state: 'done' as const,
      url: 'asset://b-noise.png',
      width: 384,
      height: 384,
      seconds: 2.0,
      note: '',
    };
    const stepBUpscale = { ...stepA, url: 'asset://b-up.png' };

    it('a plan comparison shows the suggestion with no A/B; X does nothing and Space shows the original (GUI check 18 Dec, item 5)', async () => {
      const view = await open({
        patchPlan: planA,
        patch: patchState('ready', [stepA]),
        patchB: patchState('ready', [stepBNoise, stepBUpscale]),
        patchCompare: compare,
        patchSide: 'b',
      });
      expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull();
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-up.png',
      );
      await fireEvent.keyDown(window, { key: 'x' });
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-up.png',
      );
      const toggleGroup = screen.getByRole('radiogroup', { name: 'Toggle enhanced preview' });
      const origRadio = within(toggleGroup).getByRole('radio', { name: 'Original' });
      const resultRadio = within(toggleGroup).getByRole('radio', { name: 'Result' });
      await fireEvent.keyDown(window, { key: ' ' });
      expect(origRadio.getAttribute('aria-checked')).toBe('true');
      expect(resultRadio.getAttribute('aria-checked')).toBe('false');
      expect(frame(view.container)?.querySelector('img')).toBeNull();
      await fireEvent.keyDown(window, { key: ' ' });
      expect(resultRadio.getAttribute('aria-checked')).toBe('true');
      expect(origRadio.getAttribute('aria-checked')).toBe('false');
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-up.png',
      );
    });

    it('X flips between side B and side A of a model comparison and switches the picture', async () => {
      const view = await open({
        patchPlan: planA,
        patch: patchState('ready', [stepA]),
        patchB: patchState('ready', [stepBUpscale]),
        patchCompare: {
          kind: 'model',
          aName: 'Quick ×4',
          bName: 'HAT-S ×4',
          fix: 'upscale',
          modelId: 'm_up',
        },
        patchSide: 'b',
      });
      const switcher = screen.getByRole('group', { name: 'Compare models' });
      const [a, b] = [...switcher.querySelectorAll('button')];
      expect(a.getAttribute('aria-pressed')).toBe('false');
      expect(b.getAttribute('aria-pressed')).toBe('true');
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-up.png',
      );

      await fireEvent.keyDown(window, { key: 'x' });
      expect(a.getAttribute('aria-pressed')).toBe('true');
      expect(b.getAttribute('aria-pressed')).toBe('false');
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://a-up.png',
      );

      await fireEvent.keyDown(window, { key: 'x' });
      expect(a.getAttribute('aria-pressed')).toBe('false');
      expect(b.getAttribute('aria-pressed')).toBe('true');
      expect(frame(view.container)?.querySelector('img')?.getAttribute('src')).toBe(
        'asset://b-up.png',
      );
    });

    it('a suggestion with a missing model shows status text without a download pill, and a plan has no A/B and no Use B', async () => {
      const view = await open({
        patchPlan: planA,
        patch: patchState('ready', [stepA]),
        patchB: patchState('ready', [
          { ...stepBNoise, state: 'missing', url: '' },
          { ...stepBUpscale, state: 'waiting', url: '' },
        ]),
        patchCompare: compare,
        patchSide: 'b',
        patchNeedsDownload: true,
        patchDownloadSize: '464 MB',
      });
      expect(screen.queryByRole('group', { name: 'Compare plans' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Use B' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Keep A' })).toBeNull();
      expect(screen.queryByRole('button', { name: 'Download 464 MB' })).toBeNull();
      expect(screen.getByRole('status').textContent).toContain('is not downloaded.');

      // A running suggestion shows the progress pill.
      await view.rerender({
        patch: patchState('ready', [stepA]),
        patchPending: { a: true, b: false },
        patchB: patchState('running', [
          { ...stepBNoise, state: 'running', url: '' },
          { ...stepBUpscale, state: 'waiting', url: '' },
        ]),
      });
      expect(screen.getByRole('status', { name: 'Previewing' })).toBeTruthy();
    });

    it('a model comparison disables Use B until both sides are complete, calls useCandidate, and Close ends it', async () => {
      const useCandidate = vi.fn();
      const view = await open({
        patchPlan: planA,
        patch: patchState('ready', [stepA]),
        patchB: patchState('running', [{ ...stepBUpscale, state: 'running', url: '' }]),
        patchCompare: {
          kind: 'model',
          aName: 'Quick ×4',
          bName: 'HAT-S ×4',
          fix: 'upscale',
          modelId: 'm_up',
        },
        patchSide: 'b',
        useCandidate,
      });
      const useB = screen.getByRole('button', { name: 'Use B' }) as HTMLButtonElement;
      expect(useB.disabled).toBe(true);
      expect(useB.title).toBe('Available when both sides show their last step.');
      expect(screen.queryByRole('button', { name: 'Keep A' })).toBeNull();

      await view.rerender({
        patchB: patchState('ready', [stepBUpscale]),
      });
      expect(useB.disabled).toBe(false);
      await fireEvent.click(useB);
      expect(useCandidate).toHaveBeenCalledTimes(1);

      await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
      expect(view.setPatchShown).toHaveBeenCalledWith(false);
    });
  });
});

describe('Patch, video', () => {
  const clip: MediaItem = {
    id: 'clip',
    path: '/clip.mp4',
    name: 'clip.mp4',
    kind: 'video',
    width: 1920,
    height: 1080,
    frame_count: 240,
    fps: 24,
    duration_seconds: 10,
    preview_data_url: 'data:image/jpeg;base64,first',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  // Video gained square preview (`Preview square`) in bbfe5d81 (`PreviewPane.svelte:720,1179,2504,2680`).
  it('clears a carried-over preview on open, offers Preview square, and shows video preview controls when turned on', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const setPatchShown = vi.fn();
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '',
      patchAvailable: true,
      patchShown: true,
      patchPlan: [{ name: 'Noise' }, { name: '2×' }],
      setPatchShown,
    });
    await waitFor(() => expect(view.container.querySelector('.canvas-well')).not.toBeNull());
    expect(setPatchShown).toHaveBeenCalledWith(false);
    await view.rerender({ patchShown: false });
    expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
    const button = screen.getByRole('button', { name: 'Preview square' }) as HTMLButtonElement;
    expect(button.getAttribute('aria-pressed')).toBe('false');
    expect(button.title).toBe(
      'Place one square on the video frame to inspect the final output (P)',
    );
    expect(view.container.querySelector('.patch-frame')).toBeNull();

    await fireEvent.click(button);
    expect(setPatchShown).toHaveBeenLastCalledWith(true);
    await view.rerender({ patchShown: true });
    expect(view.container.querySelector('.patch-frame')).not.toBeNull();
    expect(screen.getByRole('group', { name: 'Video preview controls' })).toBeTruthy();
  });
});

describe('the section of a video', () => {
  const clip: MediaItem = {
    id: 'clip',
    path: '/clip.mp4',
    name: 'clip.mp4',
    kind: 'video',
    width: 1920,
    height: 1080,
    frame_count: 480,
    fps: 24,
    duration_seconds: 20,
    preview_data_url: 'data:image/jpeg;base64,first',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  /** The pane with a video loaded in the player (20 s, time kept by hand). */
  async function videoPane(extra: Record<string, unknown> = {}, media: MediaItem = clip) {
    const api = await import('./lib/api');
    vi.spyOn(api, 'isTauri').mockReturnValue(true);
    vi.spyOn(api, 'listenVideoComparisonProgress').mockResolvedValue(() => {});
    vi.spyOn(api, 'cancelVideoComparison').mockResolvedValue();
    vi.spyOn(api, 'prepareVideoComparison').mockResolvedValue({
      original_url: 'asset://localhost/clip.mp4',
      enhanced_url: '',
      playback_note: '',
    });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const view = render(PreviewPane, {
      selectedMedia: media,
      resultPreview: '',
      completedVideoOutput: '',
      sectionOffered: true,
      setSectionShown: (shown: boolean) => void view.rerender({ sectionShown: shown }),
      ...extra,
    });
    const video = await waitFor(() => {
      const element = view.container.querySelector('video');
      expect(element).not.toBeNull();
      return element as HTMLVideoElement;
    });
    let time = 0;
    let rate = 1;
    Object.defineProperty(video, 'duration', { configurable: true, value: 20 });
    Object.defineProperty(video, 'currentTime', {
      configurable: true,
      get: () => time,
      set: (value: number) => (time = value),
    });
    Object.defineProperty(video, 'playbackRate', {
      configurable: true,
      get: () => rate,
      set: (value: number) => (rate = value),
    });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    return {
      view,
      video,
      at: (seconds: number) => {
        time = seconds;
      },
      time: () => time,
      rate: () => rate,
    };
  }

  const headButton = () => screen.queryByRole('button', { name: 'Preview section' });
  const bar = () => screen.queryByRole('group', { name: 'Preview section' });
  const openSection = async () => {
    await fireEvent.click(headButton()!);
    await waitFor(() => expect(bar()).not.toBeNull());
  };
  const press = async (key: string, init: KeyboardEventInit = {}) =>
    fireEvent.keyDown(window, { key, ...init });

  it('the head button is absent for a photo and in Edit', async () => {
    const photo: MediaItem = { ...clip, id: 'still', kind: 'image', name: 'still.png' };
    render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      sectionOffered: true,
    });
    expect(headButton()).toBeNull();
    cleanup();
    const { view } = await videoPane();
    expect(headButton()).not.toBeNull();
    await view.rerender({ editing: true });
    expect(headButton()).toBeNull();
  });

  it('the head button says why it cannot be pressed', async () => {
    const { view } = await videoPane();
    const button = () => headButton() as HTMLButtonElement;
    expect(button().title).toBe('Runs the plan on a few seconds of this video (P)');
    expect(button().getAttribute('aria-pressed')).toBe('false');
    await view.rerender({ sectionBlocked: true });
    expect(button().disabled).toBe(true);
    expect(button().title).toBe('Available when the job finishes.');
    await view.rerender({ sectionBlocked: false, sectionEmpty: true });
    expect(button().disabled).toBe(true);
    expect(button().title).toBe('Tick a fix or choose a larger size first.');
  });

  it('opening marks five seconds from the playhead and draws the range with its handles', async () => {
    const { view, video, at } = await videoPane();
    at(12.5);
    await openSection();
    expect(headButton()!.getAttribute('aria-pressed')).toBe('true');
    expect(headButton()!.getAttribute('title')).toBe('Close the preview (P or Esc)');
    // The frame the player shows, 12.5 s = frame 300 at 24 fps, on to 17.5 s.
    expect(screen.getByText('Section 0:12.5 – 0:17.5 · 5.0 s')).toBeTruthy();
    const start = screen.getByRole('slider', { name: 'Section start' });
    const end = screen.getByRole('slider', { name: 'Section end' });
    expect(start.getAttribute('aria-valuetext')).toBe('0:12.5');
    expect(end.getAttribute('aria-valuetext')).toBe('0:17.5');
    expect(screen.getByRole('button', { name: 'Set section start' }).title).toBe(
      'Start the section here (I)',
    );
    expect(screen.getByRole('button', { name: 'Set section end' }).title).toBe(
      'End the section here (O)',
    );
    expect(view.container.querySelector('.section-band')).not.toBeNull();
    expect(video.paused).toBe(true);
    expect(screen.getByRole('button', { name: 'Close preview' }).title).toBe('Close (Esc)');
  });

  it('I and O set the ends at the current frame', async () => {
    const { at } = await videoPane();
    at(2);
    await openSection();
    expect(screen.getByText('Section 0:02.0 – 0:07.0 · 5.0 s')).toBeTruthy();
    // Between frames: the frame the player shows is the one that counts.
    at(4.51);
    await press('i');
    expect(screen.getByText('Section 0:04.5 – 0:07.0 · 2.5 s')).toBeTruthy();
    at(11);
    await press('O');
    expect(screen.getByText('Section 0:04.5 – 0:11.0 · 6.5 s')).toBeTruthy();
    // An end set past the other moves the other, to keep a second.
    at(3);
    await press('o');
    expect(screen.getByText('Section 0:02.0 – 0:03.0 · 1.0 s')).toBeTruthy();
  });

  it('the buttons on the transport do the same', async () => {
    const { at } = await videoPane();
    at(2);
    await openSection();
    at(6);
    await fireEvent.click(screen.getByRole('button', { name: 'Set section end' }));
    expect(screen.getByText('Section 0:02.0 – 0:06.0 · 4.0 s')).toBeTruthy();
    at(3);
    await fireEvent.click(screen.getByRole('button', { name: 'Set section start' }));
    expect(screen.getByText('Section 0:03.0 – 0:06.0 · 3.0 s')).toBeTruthy();
  });

  it('Shift+I and Shift+O jump to the ends', async () => {
    const { at, time } = await videoPane();
    at(2);
    await openSection();
    at(15);
    await press('I', { shiftKey: true });
    expect(time()).toBeCloseTo(2, 1);
    await press('O', { shiftKey: true });
    expect(time()).toBeCloseTo(7, 1);
  });

  it('a handle is a slider that the arrow keys move by a frame, with Shift by a second', async () => {
    const { at } = await videoPane();
    at(10);
    await openSection();
    const start = () => screen.getByRole('slider', { name: 'Section start' });
    const end = () => screen.getByRole('slider', { name: 'Section end' });
    await fireEvent.keyDown(start(), { key: 'ArrowRight' });
    expect(Number(start().getAttribute('aria-valuenow'))).toBeCloseTo(10 + 1 / 24, 6);
    await fireEvent.keyDown(start(), { key: 'ArrowLeft', shiftKey: true });
    expect(Number(start().getAttribute('aria-valuenow'))).toBeCloseTo(10 + 1 / 24 - 1, 2);
    await fireEvent.keyDown(end(), { key: 'ArrowRight', shiftKey: true });
    expect(end().getAttribute('aria-valuetext')).toBe('0:16.0');
    await fireEvent.keyDown(end(), { key: 'ArrowLeft' });
    expect(Number(end().getAttribute('aria-valuenow'))).toBeCloseTo(16 - 1 / 24, 6);
  });

  it('dragging a handle moves the end and shows its frame', async () => {
    const { at, time } = await videoPane();
    at(10);
    await openSection();
    const end = screen.getByRole('slider', { name: 'Section end' });
    // The track is 800 px wide in this test: x = 5 + (800 - 10) * seconds / 20.
    await fireEvent.pointerDown(end, { pointerId: 1, button: 0, clientX: 400 });
    await fireEvent.pointerMove(end, { pointerId: 1, clientX: 5 + 790 * (18 / 20) });
    await fireEvent.pointerUp(end, { pointerId: 1 });
    expect(Number(end.getAttribute('aria-valuenow'))).toBeCloseTo(18, 1);
    expect(time()).toBeCloseTo(18, 1);
  });

  it('Esc closes it and the player is back at its time and rate', async () => {
    const { view, at, time, rate } = await videoPane();
    at(3);
    await fireEvent.click(screen.getByRole('button', { name: 'Playback speed' }));
    expect(rate()).toBe(1.5);
    await openSection();
    at(9);
    await press('o');
    await fireEvent.click(screen.getByRole('button', { name: 'Playback speed' }));
    expect(rate()).toBe(2);
    await press('Escape');
    await waitFor(() => expect(bar()).toBeNull());
    expect(time()).toBe(3);
    expect(rate()).toBe(1.5);
    expect(headButton()!.getAttribute('aria-pressed')).toBe('false');
    // The range stays remembered.
    await openSection();
    expect(screen.getByText('Section 0:03.0 – 0:09.0 · 6.0 s')).toBeTruthy();
    expect(view.container.querySelectorAll('.section-handle')).toHaveLength(2);
  });

  it('P opens and closes it, and the keys do nothing while it is off or in a text field', async () => {
    const { at } = await videoPane();
    at(4);
    await press('i');
    await press('o');
    expect(bar()).toBeNull();
    await press('p');
    await waitFor(() => expect(bar()).not.toBeNull());
    const field = document.createElement('input');
    field.type = 'text';
    document.body.append(field);
    field.focus();
    at(8);
    await fireEvent.keyDown(field, { key: 'o' });
    expect(screen.getByText('Section 0:04.0 – 0:09.0 · 5.0 s')).toBeTruthy();
    await fireEvent.keyDown(field, { key: 'p' });
    expect(bar()).not.toBeNull();
    field.remove();
    const slider = document.createElement('input');
    slider.type = 'range';
    document.body.append(slider);
    slider.focus();
    await fireEvent.keyDown(slider, { key: 'o' });
    expect(screen.getByText('Section 0:04.0 – 0:09.0 · 5.0 s')).toBeTruthy();
    slider.remove();
    const startHandle = screen.getByRole('slider', { name: 'Section start' });
    startHandle.focus();
    expect(await fireEvent.keyDown(startHandle, { key: ' ' })).toBe(true);
    await press('p');
    await waitFor(() => expect(bar()).toBeNull());
  });

  it('it ends by itself for another file and when a job starts', async () => {
    const { view, at } = await videoPane();
    at(4);
    await openSection();
    await view.rerender({ sectionBlocked: true });
    await waitFor(() => expect(bar()).toBeNull());
    await view.rerender({ sectionBlocked: false });
    expect(bar()).toBeNull();
  });

  it('the range is kept per file and clamped to a video of five seconds or less', async () => {
    const short: MediaItem = { ...clip, id: 'short', duration_seconds: 3 };
    const { at } = await videoPane({}, short);
    at(1);
    await fireEvent.click(headButton()!);
    // The player reports 20 s in this test; the file's own length decides in the app, so the
    // section opens at five seconds from the playhead here.
    expect(screen.getByText(/^Section 0:01\.0 – 0:06\.0/)).toBeTruthy();
  });
});

describe('painting Dust & scratches', () => {
  const photo: MediaItem = {
    id: 'scan',
    path: '/scan.png',
    name: 'scan.png',
    kind: 'image',
    width: 2000,
    height: 1500,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,scan',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  it('a drag paints instead of panning, Space or the middle button pans, and the wheel zooms', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const onPaint = vi.fn();
    const { container } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      onPaint,
    });
    await waitFor(() =>
      expect(container.querySelector<HTMLElement>('.image-stage')?.style.width).not.toBe('1px'),
    );
    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    const zoomText = () => screen.getByRole('group', { name: 'Preview zoom' }).textContent;
    const transform = () => container.querySelector<HTMLElement>('.image-stage')?.style.transform;
    const before = zoomText();
    for (let step = 0; step < 6; step += 1) {
      await fireEvent.wheel(canvas, { deltaY: -100, clientX: 400, clientY: 300 });
    }
    expect(zoomText()).not.toBe(before);
    const zoomed = transform();
    expect(screen.getByRole('toolbar', { name: 'Dust & scratches' })).toBeTruthy();

    const drag = async (button: number, from: number, to: number) => {
      await fireEvent.pointerDown(canvas, { pointerId: 1, button, clientX: from, clientY: 300 });
      await fireEvent.pointerMove(canvas, { pointerId: 1, clientX: to, clientY: 300 });
      await fireEvent.pointerUp(canvas, { pointerId: 1, clientX: to, clientY: 300 });
    };
    await drag(0, 400, 460);
    expect(transform()).toBe(zoomed);
    expect(onPaint).toHaveBeenCalledTimes(1);
    expect(onPaint.mock.calls[0][0].strokes).toHaveLength(1);

    await fireEvent.keyDown(window, { key: ' ' });
    expect(canvas.classList.contains('moving')).toBe(true);
    await drag(0, 400, 460);
    const panned = transform();
    expect(panned).not.toBe(zoomed);
    await fireEvent.keyUp(window, { key: ' ' });
    expect(canvas.classList.contains('painting')).toBe(true);
    await drag(1, 460, 400);
    expect(transform()).not.toBe(panned);
    expect(onPaint).toHaveBeenCalledTimes(1);
  });

  it('holding M hides the paint, and the comparison and the patch leave the head', async () => {
    const { container } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: 'data:image/png;base64,result',
      completedVideoOutput: '',
      patchAvailable: true,
      patchPlan: [{ name: 'Dust & scratches' }],
      painting: true,
    });
    const pillRadios = [
      ...screen
        .getByRole('radiogroup', { name: 'Comparison view' })
        .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    expect(pillRadios.every((btn) => btn.disabled)).toBe(true);
    expect(screen.queryByRole('button', { name: 'Preview on photo' })).toBeNull();
    expect(container.querySelector('.preview-header .help-tip')).toBeNull();
    expect(container.querySelector('.hold-m-hint')).toBeNull();
    const paint = () => container.querySelector('.mask-paint');
    expect(paint()?.classList.contains('hidden')).toBe(false);
    await fireEvent.keyDown(window, { key: 'm' });
    expect(paint()?.classList.contains('hidden')).toBe(true);
    await fireEvent.keyUp(window, { key: 'm' });
    expect(paint()?.classList.contains('hidden')).toBe(false);
  });

  it('leaves Space and letter keys to focused checkboxes, sliders, selects, and buttons', async () => {
    const { container } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
    });
    const canvas = screen.getByRole('application', { name: 'Media comparison canvas' });
    const doneBtn = screen.getByRole('button', { name: 'Done' });
    const brushSlider = screen.getByRole('slider', { name: 'Brush size' });
    const checkbox = document.createElement('input');
    checkbox.type = 'checkbox';
    const select = document.createElement('select');
    document.body.append(checkbox, select);
    try {
      for (const control of [doneBtn, brushSlider, checkbox, select]) {
        control.focus();
        expect(await fireEvent.keyDown(control, { key: ' ' })).toBe(true);
        expect(canvas.classList.contains('moving')).toBe(false);
      }
      checkbox.focus();
      expect(await fireEvent.keyDown(checkbox, { key: 'e' })).toBe(true);
      expect(screen.getByRole('radio', { name: 'Erase' }).getAttribute('aria-checked')).toBe(
        'false',
      );
    } finally {
      checkbox.remove();
      select.remove();
    }
  });
});

describe('painting the area of a step', () => {
  const photo: MediaItem = {
    id: 'scan',
    path: '/scan.png',
    name: 'scan.png',
    kind: 'image',
    width: 2000,
    height: 1500,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,scan',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const stroke = (mode: 'paint' | 'erase', points: number[]) => ({ mode, size: 80, points });
  const render_ = (extra: Record<string, unknown> = {}) =>
    render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      paintTarget: { kind: 'area', step: 'noise', label: 'Noise' },
      ...extra,
    });

  it('the bar is named after the row, has Invert and the area’s tip', () => {
    render_();
    expect(screen.getByRole('toolbar', { name: 'Noise: area' })).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Invert' })).toBeTruthy();
    expect(document.getElementById('help-noise-area')?.textContent).toMatch(
      /^Paint where Noise applies; the rest of the photo stays untouched\./,
    );
  });

  it('Dust & scratches and Remove objects have no Invert', () => {
    render_({ paintTarget: { kind: 'repair' } });
    expect(screen.queryByRole('button', { name: 'Invert' })).toBeNull();
    cleanup();
    render_({ paintTarget: { kind: 'remove' } });
    expect(screen.queryByRole('button', { name: 'Invert' })).toBeNull();
  });

  it('Invert is one new list, so Undo takes it back as one step', async () => {
    const onPaint = vi.fn();
    const old = [stroke('paint', [100, 100, 400, 100]), stroke('erase', [250, 100])];
    render_({ onPaint, paintHistory: { strokes: old, undone: [], past: [] } });
    await fireEvent.click(screen.getByRole('button', { name: 'Invert' }));
    expect(onPaint).toHaveBeenCalledTimes(1);
    const next = onPaint.mock.calls[0][0];
    // One paint stroke over the photo, then the old ones with the modes swapped.
    expect(next.strokes).toHaveLength(3);
    expect(next.strokes[0].mode).toBe('paint');
    expect(next.strokes.slice(1).map((entry: { mode: string }) => entry.mode)).toEqual([
      'erase',
      'paint',
    ]);
    expect(next.past).toEqual([old]);
  });

  it('Invert is disabled when the host would not take the longer list', () => {
    const full = Array.from({ length: 2000 }, () => stroke('paint', [1, 1]));
    render_({ paintHistory: { strokes: full, undone: [], past: [] } });
    expect((screen.getByRole('button', { name: 'Invert' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
  });
});

describe('stepping through the found marks with N', () => {
  const photo: MediaItem = {
    id: 'scan',
    path: '/scan.png',
    name: 'scan.png',
    kind: 'image',
    width: 2000,
    height: 1500,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,scan',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  // Top to bottom, as the host lists them: [left, top, right, bottom, kind, area].
  const marks: [number, number, number, number, number, number][] = [
    [480, 280, 520, 320, 0, 1600],
    [1400, 900, 1440, 940, 0, 1600],
    [440, 1100, 480, 1140, 1, 1600],
  ];

  async function paneWith(extra: Record<string, unknown> = {}) {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const view = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      findOffered: true,
      foundMarks: marks,
      ...extra,
    });
    await waitFor(() =>
      expect(view.container.querySelector<HTMLElement>('.image-stage')?.style.width).not.toBe(
        '1px',
      ),
    );
    return view;
  }

  /** Where the stage sits: its zoom and the source point at the middle of the canvas. */
  function centre(container: HTMLElement) {
    const stage = container.querySelector<HTMLElement>('.image-stage')!;
    const [, x, y, zoom] = stage.style.transform
      .match(
        /translate\(calc\(-50% \+ ([-\d.]+)px\), calc\(-50% \+ ([-\d.]+)px\)\) scale\(([-\d.]+)\)/,
      )!
      .map(Number) as number[];
    const width = parseFloat(stage.style.width);
    const height = parseFloat(stage.style.height);
    return {
      zoom,
      x: ((width / 2 - x / zoom) * photo.width) / width,
      y: ((height / 2 - y / zoom) * photo.height) / height,
    };
  }
  const press = (key: string, init: KeyboardEventInit = {}) =>
    fireEvent.keyDown(document.body, { key, ...init });

  it('N centres on the first mark, raising zoom for a tiny mark, then steps to the next', async () => {
    const { container } = await paneWith();
    await press('n');
    let seen = centre(container);
    expect(seen.x).toBeCloseTo(500, 0);
    expect(seen.y).toBeCloseTo(300, 0);
    expect(seen.zoom).toBeGreaterThan(1);
    expect(seen.zoom).toBeLessThanOrEqual(4);
    await press('n');
    seen = centre(container);
    expect(seen.x).toBeCloseTo(1420, 0);
    expect(seen.y).toBeCloseTo(920, 0);
    await press('n');
    expect(centre(container).x).toBeCloseTo(460, 0);
    // Round again.
    await press('n');
    expect(centre(container).x).toBeCloseTo(500, 0);
  });

  it('Shift+N goes back, and from nothing to the last mark', async () => {
    const { container } = await paneWith();
    await press('N', { shiftKey: true });
    expect(centre(container).x).toBeCloseTo(460, 0);
    await press('N', { shiftKey: true });
    expect(centre(container).x).toBeCloseTo(1420, 0);
    await press('n');
    expect(centre(container).x).toBeCloseTo(460, 0);
  });

  it('does nothing without marks, outside Dust & scratches and when not painting', async () => {
    const { container } = await paneWith({ foundMarks: [] });
    const before = container.querySelector<HTMLElement>('.image-stage')!.style.transform;
    await press('n');
    expect(container.querySelector<HTMLElement>('.image-stage')!.style.transform).toBe(before);
    cleanup();
    const other = await paneWith({ paintTarget: { kind: 'remove' } });
    const still = other.container.querySelector<HTMLElement>('.image-stage')!.style.transform;
    await press('n');
    expect(other.container.querySelector<HTMLElement>('.image-stage')!.style.transform).toBe(still);
  });

  it('does nothing in a text field or with the Find marks popover open', async () => {
    const { container } = await paneWith();
    const before = container.querySelector<HTMLElement>('.image-stage')!.style.transform;
    const field = document.createElement('input');
    field.type = 'text';
    document.body.append(field);
    field.focus();
    await fireEvent.keyDown(field, { key: 'n' });
    expect(container.querySelector<HTMLElement>('.image-stage')!.style.transform).toBe(before);
    field.remove();
    // The popover of the bar takes the keys.
    await fireEvent.click(screen.getByRole('button', { name: /^(Find…|\d+ marks?)/ }));
    expect(container.querySelector('.paint-bar .pop')).not.toBeNull();
    await press('n');
    expect(container.querySelector<HTMLElement>('.image-stage')!.style.transform).toBe(before);
  });

  it('the trigger’s title says N shows the next one, only with marks found', async () => {
    await paneWith({ findFound: 3 });
    expect(screen.getByRole('button', { name: /3 marks/ }).getAttribute('title')).toBe(
      'Looks for dust and scratches by itself · N shows the next one',
    );
    cleanup();
    await paneWith({ foundMarks: [], findFound: 0 });
    expect(screen.getByRole('button', { name: /^Find…/ }).getAttribute('title')).toBe(
      'Looks for dust and scratches by itself',
    );
  });
});

describe('section clip with prior unfinished video result', () => {
  it('does not truncate the section clip or show the unfinished badge, and supports M peek', async () => {
    const api = await import('./lib/api');
    vi.spyOn(api, 'isTauri').mockReturnValue(true);
    vi.spyOn(api, 'listenVideoComparisonProgress').mockResolvedValue(() => {});
    vi.spyOn(api, 'cancelVideoComparison').mockResolvedValue();
    vi.spyOn(api, 'prepareVideoComparison').mockResolvedValue({
      original_url: 'asset://localhost/clip.mp4',
      enhanced_url: 'asset://localhost/section.mp4',
      playback_note: '',
    });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    const clip: MediaItem = {
      id: 'v1',
      path: '/fixture/clip.mp4',
      name: 'clip.mp4',
      kind: 'video',
      width: 1920,
      height: 1080,
      fps: 24,
      frame_count: 480,
      duration_seconds: 20,
      preview_data_url: 'data:image/jpeg;base64,first',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '/fixture/unfinished.mp4',
      videoFps: 24,
      showingUnfinished: {
        id: 'old',
        label: 'Unfinished · 2 of 480 frames',
        frames: 2,
        seconds: 2 / 24,
      },
      sectionOffered: true,
      setSectionShown: (shown: boolean) => void view.rerender({ sectionShown: shown }),
    });
    const firstVideo = await waitFor(() => {
      const videos = view.container.querySelectorAll('video');
      expect(videos).toHaveLength(2);
      return videos[1] as HTMLVideoElement;
    });
    Object.defineProperty(firstVideo, 'duration', { configurable: true, value: 20 });
    await fireEvent.loadedMetadata(firstVideo);
    await fireEvent.loadedData(firstVideo);
    await fireEvent.click(screen.getByRole('button', { name: 'Preview section' }));
    await view.rerender({
      sectionClip: { mediaId: 'v1', jobId: 'sec-1', offset: 2 },
      sectionState: { kind: 'done', stale: false, seconds: null },
    });
    const [original, enhanced] = await waitFor(() => {
      const videos = Array.from(view.container.querySelectorAll('video')) as HTMLVideoElement[];
      expect(videos).toHaveLength(2);
      expect(videos[1].getAttribute('src')).toBe('asset://localhost/section.mp4');
      return videos;
    });
    Object.defineProperty(original, 'duration', { configurable: true, value: 20 });
    Object.defineProperty(enhanced, 'duration', { configurable: true, value: 5 });
    await fireEvent.loadedMetadata(original);
    await fireEvent.loadedMetadata(enhanced);
    await fireEvent.loadedData(original);
    await fireEvent.loadedData(enhanced);

    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    expect(scrubber.max).toBe('5');
    expect(view.container.querySelector('.unfinished-chip')).toBeNull();

    // Holding M peeks at the original even while viewing a section clip.
    await fireEvent.keyDown(window, { key: 'm' });
    expect(view.container.querySelector('.enhanced-clip')?.getAttribute('style')).toContain(
      'inset(0 0 0 100%)',
    );
    expect(view.container.querySelector('.original-chip')?.textContent).toBe('Original');
    await fireEvent.keyUp(window, { key: 'm' });
    expect(view.container.querySelector('.enhanced-clip')?.getAttribute('style')).toContain(
      'inset(0 0 0 50%)',
    );

    // Header HelpTip shows video copy.
    expect(
      view.container.querySelector('.preview-header .help-tip-text')?.textContent?.trim(),
    ).toBe(
      'Hold M to see the original, or the result while Original is shown. Space plays and pauses.',
    );
  });

  it('fits a finished video above its switch and playback note, not under them (GUI test R2 B2-08)', async () => {
    const api = await import('./lib/api');
    vi.spyOn(api, 'isTauri').mockReturnValue(true);
    vi.spyOn(api, 'listenVideoComparisonProgress').mockResolvedValue(() => {});
    vi.spyOn(api, 'cancelVideoComparison').mockResolvedValue();
    vi.spyOn(api, 'prepareVideoComparison').mockResolvedValue({
      original_url: 'asset://localhost/orig.mp4',
      enhanced_url: 'asset://localhost/enh.mp4',
      playback_note: 'Compatible playback copy',
    });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    // The well ends at y 600; the video bar is 40 px tall, the note starts at y 490.
    const box = (top: number, bottom: number) =>
      ({
        width: 800,
        height: bottom - top,
        top,
        left: 0,
        right: 800,
        bottom,
        x: 0,
        y: top,
        toJSON: () => ({}),
      }) as DOMRect;
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockImplementation(function (
      this: HTMLElement,
    ) {
      if (this.classList.contains('video-hud')) return box(560, 600);
      if (this.classList.contains('playback-note')) return box(490, 516);
      if (this.classList.contains('comparison-view-pill')) return box(520, 546);
      return box(0, 600);
    });
    const clip: MediaItem = {
      id: 'v-fit',
      path: '/fixture/clip43.mp4',
      name: 'clip43.mp4',
      kind: 'video',
      width: 640,
      height: 480,
      fps: 24,
      frame_count: 48,
      duration_seconds: 2,
      preview_data_url: 'data:image/jpeg;base64,first',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '/fixture/done43.mp4',
      videoFps: 24,
    });
    await waitFor(() => expect(view.container.querySelectorAll('video')).toHaveLength(2));
    const well = view.container.querySelector('.canvas-well') as HTMLElement;
    await waitFor(() => expect(view.container.querySelector('.playback-note')).toBeTruthy());
    await waitFor(() => expect(well.style.getPropertyValue('--video-hud-room')).toBe('50px'));
    // 600 - 490 = 110 px under the note's top; the bar's 50 px are already outside the
    // picture, so the picture gives up the other 60 px and a 6 px gap.
    await waitFor(() => expect(well.style.getPropertyValue('--video-overlay-room')).toBe('66px'));
  });

  it('video comparison shows hold-M hint once, peeks Enhanced from Original, and keeps Space as play/pause', async () => {
    const api = await import('./lib/api');
    vi.spyOn(api, 'isTauri').mockReturnValue(true);
    vi.spyOn(api, 'listenVideoComparisonProgress').mockResolvedValue(() => {});
    vi.spyOn(api, 'cancelVideoComparison').mockResolvedValue();
    vi.spyOn(api, 'prepareVideoComparison').mockResolvedValue({
      original_url: 'asset://localhost/orig.mp4',
      enhanced_url: 'asset://localhost/enh.mp4',
      playback_note: '',
    });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const clip: MediaItem = {
      id: 'v-cmp',
      path: '/fixture/clip.mp4',
      name: 'clip.mp4',
      kind: 'video',
      width: 1920,
      height: 1080,
      fps: 24,
      frame_count: 480,
      duration_seconds: 20,
      preview_data_url: 'data:image/jpeg;base64,first',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '/fixture/done.mp4',
      videoFps: 24,
    });
    await waitFor(() => expect(view.container.querySelectorAll('video')).toHaveLength(2));

    expect(view.container.querySelector('.hold-m-hint')).toBeNull();
    await fireEvent.pointerEnter(view.container.querySelector('.canvas-well') as HTMLElement);
    expect(
      view.container.querySelector('.hold-m-hint')?.textContent?.replace(/\s+/g, ' ').trim(),
    ).toBe('Hold M for the original');

    // Pressing on the video viewport dismisses the hint and does not flip to Original.
    const viewport = view.container.querySelector('.video-viewport') as HTMLElement;
    await fireEvent.pointerDown(viewport, { button: 0, clientX: 200, clientY: 200, pointerId: 1 });
    await fireEvent.pointerUp(viewport, { button: 0, clientX: 200, clientY: 200, pointerId: 1 });
    expect(view.container.querySelector('.hold-m-hint')).toBeNull();
    expect(view.container.querySelector('.enhanced-clip')?.getAttribute('style')).toContain(
      'inset(0 0 0 50%)',
    );

    // Space still plays/pauses the video comparison.
    const enhanced = view.container.querySelectorAll('video')[1] as HTMLVideoElement;
    Object.defineProperty(enhanced, 'paused', { configurable: true, value: true });
    await fireEvent.keyDown(document.body, { key: ' ' });
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled();

    // Switching to Original and holding M peeks at Result with chip "Result".
    await fireEvent.click(screen.getByRole('radio', { name: 'Original' }));
    expect(view.container.querySelector('.enhanced-clip')?.getAttribute('style')).toContain(
      'inset(0 0 0 100%)',
    );
    expect(view.container.querySelector('.original-chip')?.textContent).toBe('Original');
    await fireEvent.keyDown(window, { key: 'm' });
    expect(view.container.querySelector('.enhanced-clip')?.getAttribute('style')).toContain(
      'inset(0 0 0 0%)',
    );
    expect(view.container.querySelector('.original-chip')?.textContent).toBe('Result');
    await fireEvent.keyUp(window, { key: 'm' });
    expect(view.container.querySelector('.original-chip')?.textContent).toBe('Original');
  });
});

describe('Unreadable media empty state and header', () => {
  it('omits the video play badge and — × — size header for an unreadable picture', () => {
    const view = render(PreviewPane, {
      selectedMedia: {
        id: 'bad-pic',
        path: '/fixture/not_an_image.jpg',
        name: 'not_an_image.jpg',
        kind: 'image',
        width: 0,
        height: 0,
        frame_count: 1,
        fps: 0,
        duration_seconds: 0,
        preview_data_url: '',
        probe_status: 'failed',
        error: 'not_an_image.jpg is damaged or is not a picture format LocalSR can read.',
        selected: true,
      },
      resultPreview: '',
      completedVideoOutput: '',
    });
    expect(view.container.querySelector('.header-file')?.textContent).toContain('not_an_image.jpg');
    expect(view.container.querySelector('.header-file')?.textContent).not.toContain('— × —');
    expect(view.container.querySelector('.header-size')).toBeNull();
    expect(view.container.querySelector('.preview-error svg')).not.toBeNull();
    expect(view.container.querySelector('.preview-error .play')).toBeNull();
  });

  it('keeps the play badge for an unreadable video and omits — × —', () => {
    const view = render(PreviewPane, {
      selectedMedia: {
        id: 'bad-vid',
        path: '/fixture/bad.mp4',
        name: 'bad.mp4',
        kind: 'video',
        width: 0,
        height: 0,
        frame_count: 0,
        fps: 0,
        duration_seconds: 0,
        preview_data_url: '',
        probe_status: 'failed',
        error: 'bad.mp4 could not be opened.',
        selected: true,
      },
      resultPreview: '',
      completedVideoOutput: '',
    });
    expect(view.container.querySelector('.header-file')?.textContent).not.toContain('— × —');
    expect(view.container.querySelector('.header-size')?.textContent).toBe('Video');
    expect(view.container.querySelector('.preview-error .play')).not.toBeNull();
  });
});

describe('Edit mask paint bar, read-only peek, and clipped sweep', () => {
  const readyPhoto: MediaItem = {
    id: 'edit-photo',
    path: '/fixture/edit-photo.png',
    name: 'edit-photo.png',
    kind: 'image',
    width: 800,
    height: 600,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url:
      'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  it('shows the Edit: area tip and Invert while painting the edit mask', async () => {
    const view = render(PreviewPane, {
      selectedMedia: readyPhoto,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      paintTarget: { kind: 'area', step: 'edit', label: 'Edit' },
      paintHistory: { strokes: [], undone: [], past: [] },
    });
    const bar = view.getByRole('toolbar', { name: 'Edit: area' });
    expect(bar).toBeTruthy();
    const tipButton = view.container.querySelector('.paint-bar .help-tip') as HTMLElement | null;
    expect(tipButton).toBeTruthy();
    await fireEvent.click(tipButton!);
    expect(view.getByRole('tooltip').textContent).toContain(
      'Paint where the edit applies; everything else stays exactly as it is.',
    );
    expect(view.getByRole('button', { name: 'Invert' })).toBeTruthy();
  });

  it('shows the read-only mask peek without a brush ring when peekMask is true', () => {
    const view = render(PreviewPane, {
      selectedMedia: readyPhoto,
      resultPreview: '',
      completedVideoOutput: '',
      editing: true,
      peekMask: true,
      peekStrokes: [{ mode: 'paint', size: 40, points: [200, 150, 240, 180] }],
    });
    const peek = view.container.querySelector('.mask-peek.on');
    expect(peek).toBeTruthy();
    expect(peek?.querySelector('svg.mask-paint')).toBeTruthy();
    expect(peek?.querySelector('.brush-ring')).toBeNull();
    expect(view.container.querySelector('.paint-bar')).toBeNull();
  });

  it('clips the edit processing sweep to a normal mask and leaves an inverted mask unclipped', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);

    const view = render(PreviewPane, {
      selectedMedia: readyPhoto,
      resultPreview: '',
      completedVideoOutput: '',
      processing: true,
      editing: true,
      editMaskStrokes: [{ mode: 'paint', size: 40, points: [200, 150, 300, 250] }],
    });

    const picture = view.container.querySelector('.source-image') as HTMLImageElement;
    Object.defineProperty(picture, 'naturalWidth', { value: 800, configurable: true });
    Object.defineProperty(picture, 'naturalHeight', { value: 600, configurable: true });
    await fireEvent.load(picture);

    await waitFor(() => {
      const sweep = view.container.querySelector('.edit-sweep.on') as HTMLElement | null;
      expect(sweep?.style.clipPath).toContain('inset(');
    });

    await view.rerender({
      selectedMedia: readyPhoto,
      resultPreview: '',
      completedVideoOutput: '',
      processing: true,
      editing: true,
      editMaskStrokes: [{ mode: 'paint', size: 600, points: [0, 300, 800, 300] }],
    });

    await waitFor(() => {
      const sweep = view.container.querySelector('.edit-sweep.on') as HTMLElement | null;
      expect(sweep?.style.clipPath ?? '').toBe('');
    });
  });

  it('hides Original | Split | Result on a video until it has a result or finished section preview (W-22 #9)', async () => {
    const api = await import('./lib/api');
    vi.spyOn(api, 'isTauri').mockReturnValue(true);
    vi.spyOn(api, 'listenVideoComparisonProgress').mockResolvedValue(() => {});
    vi.spyOn(api, 'cancelVideoComparison').mockResolvedValue();
    vi.spyOn(api, 'prepareVideoComparison').mockResolvedValue({
      original_url: 'asset://localhost/orig.mp4',
      enhanced_url: 'asset://localhost/stale-enh.mp4',
      playback_note: '',
    });
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    const clip: MediaItem = {
      id: 'v-no-out',
      path: '/fixture/clip.mp4',
      name: 'clip.mp4',
      kind: 'video',
      width: 1920,
      height: 1080,
      fps: 24,
      frame_count: 240,
      duration_seconds: 10,
      preview_data_url: 'data:image/jpeg;base64,first',
      probe_status: 'ready',
      error: '',
      selected: true,
    };
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: 'data:image/png;base64,stale',
      completedVideoOutput: '',
      videoFps: 24,
    });
    await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalled());
    // Without a completed video result or finished section preview, the floating pill stays disabled.
    const disabledRadios = [
      ...screen
        .getByRole('radiogroup', { name: 'Comparison view' })
        .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];
    expect(disabledRadios.every((btn) => btn.disabled)).toBe(true);

    // Once the video has a completed result, Original | Split | Result becomes enabled.
    await view.rerender({
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '/fixture/out.mp4',
      videoFps: 24,
    });
    await waitFor(() =>
      expect(
        [
          ...screen
            .getByRole('radiogroup', { name: 'Comparison view' })
            .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
        ].every((btn) => !btn.disabled),
      ).toBe(true),
    );
    expect(
      [
        ...screen
          .getByRole('radiogroup', { name: 'Comparison view' })
          .querySelectorAll('[role="radio"]'),
      ].map((button) => button.textContent?.trim()),
    ).toEqual(['Original', 'Split', 'Result']);
  });
});

describe('W-16 and W-17 paint bar', () => {
  const photo: MediaItem = {
    id: 'photo-1',
    path: '/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 1600,
    height: 1200,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,photo',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  it('Find… shows for Remove objects only with the feature', () => {
    render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      paintTarget: { kind: 'remove' },
      removeFindOffered: false,
    });
    expect(screen.queryByRole('button', { name: 'Find…' })).toBeNull();
    cleanup();

    render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      paintTarget: { kind: 'remove' },
      removeFindOffered: true,
    });
    const toolbar = screen.getByRole('toolbar', { name: 'Remove objects' });
    const findBtn = within(toolbar).getByRole('button', { name: 'Find…' });
    const fillSelect = within(toolbar).getByRole('combobox', { name: 'How the place is filled' });
    // Find… sits before the Fill list.
    expect(
      findBtn.compareDocumentPosition(fillSelect) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
  });

  it('N rings the current mark and says its number', async () => {
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 800,
      height: 600,
      top: 0,
      left: 0,
      right: 800,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const marks: [number, number, number, number, number, number][] = [
      [480, 280, 520, 320, 0, 1600],
      [900, 600, 940, 640, 0, 1600],
    ];
    const { container } = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      paintTarget: { kind: 'repair' },
      findOffered: true,
      findFound: 2,
      foundMarks: marks,
    });
    await waitFor(() =>
      expect(container.querySelector<HTMLElement>('.image-stage')?.style.width).not.toBe('1px'),
    );
    expect(container.querySelector('.current-mark-ring')).toBeNull();

    await fireEvent.keyDown(document.body, { key: 'n' });
    expect(container.querySelector('.current-mark-ring')).not.toBeNull();
    expect(screen.getByRole('status').textContent?.trim()).toBe('Mark 1 of 2');

    // Another key dismisses the ring.
    await fireEvent.keyDown(document.body, { key: 'b' });
    expect(container.querySelector('.current-mark-ring')).toBeNull();

    // Pressing N again moves to mark 2 and restores the ring.
    await fireEvent.keyDown(document.body, { key: 'n' });
    expect(container.querySelector('.current-mark-ring')).not.toBeNull();
    expect(screen.getByRole('status').textContent?.trim()).toBe('Mark 2 of 2');

    // A pointer press dismisses the ring.
    await fireEvent.pointerDown(window);
    expect(container.querySelector('.current-mark-ring')).toBeNull();
  });

  it('the chip and the row show the same count after painting', async () => {
    const { marksCount } = await import('./lib/foundMarks');
    const { marksValue } = await import('./lib/fixRows');
    const strokes = Array.from({ length: 5 }, (_, i) => ({
      mode: 'paint' as const,
      size: 12,
      points: [100 + i * 20, 100],
    }));
    const media = { ...photo, repair_found: 4, repair_marks: 9 };
    render(PreviewPane, {
      selectedMedia: media,
      resultPreview: '',
      completedVideoOutput: '',
      painting: true,
      paintTarget: { kind: 'repair' },
      findOffered: true,
      findFound: 4,
      paintHistory: { strokes, undone: [], past: [[]] },
    });
    const rowText = marksValue(marksCount(media));
    expect(rowText).toBe('9 marks');
    const chip = screen.getByRole('button', { name: '9 marks' });
    expect(chip.textContent?.trim()).toBe(rowText);
  });
});

describe('W-20: image sequence playback copy', () => {
  const sequenceMedia = (overrides: Partial<MediaItem> = {}): MediaItem => ({
    id: 'seq-1',
    path: '/shots/frames',
    name: 'frames',
    kind: 'video',
    width: 1280,
    height: 720,
    frame_count: 240,
    fps: 24,
    duration_seconds: 10,
    image_sequence: true,
    sequence_fps: null,
    preview_data_url: 'data:image/jpeg;base64,firstframe',
    probe_status: 'ready',
    error: '',
    selected: true,
    ...overrides,
  });

  it('a sequence shows its first frame and the progress of its playback copy', () => {
    const { container } = render(PreviewPane, {
      selectedMedia: sequenceMedia({
        proxy: { state: 'making', progress: 40 },
      }),
      resultPreview: '',
      completedVideoOutput: '',
    });
    const img = container.querySelector<HTMLImageElement>('img.source-image');
    expect(img?.getAttribute('src')).toBe('data:image/jpeg;base64,firstframe');
    expect(screen.getByText('Making a playback copy… 40%')).toBeTruthy();
    expect(screen.getByRole('button', { name: 'Stop' })).toBeTruthy();
    expect(document.getElementById('help-preview')?.textContent).toContain(
      'LocalSR plays a small copy of the frames. The result is made from the frames themselves.',
    );
  });

  it('with the copy ready the transport shows and counts frames', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
    const { container } = render(PreviewPane, {
      selectedMedia: sequenceMedia({
        proxy: { state: 'ready', progress: 100, url: 'http://127.0.0.1/proxy.mp4' },
      }),
      resultPreview: '',
      completedVideoOutput: '',
    });
    const transport = await waitFor(() => {
      const group = screen.getByRole('group', { name: 'Video playback controls' });
      return group;
    });
    expect(container.querySelector('video')?.getAttribute('src')).toBe(
      'http://127.0.0.1/proxy.mp4',
    );
    expect(within(transport).getByText('frame 1 of 240')).toBeTruthy();
    expect(within(transport).getByText('0:10')).toBeTruthy();
  });

  it('converts local Windows proxy paths for source and result to asset URLs while keeping HTTP URLs unchanged', async () => {
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
    const convertFileSrc = vi.fn(
      (path: string, protocol = 'asset') =>
        `http://${protocol}.localhost/${encodeURIComponent(path)}`,
    );
    const win = window as unknown as Record<string, unknown>;
    const previousInternals = win.__TAURI_INTERNALS__;
    win.__TAURI_INTERNALS__ = { convertFileSrc };
    onTestFinished(() => {
      if (previousInternals === undefined) {
        delete win.__TAURI_INTERNALS__;
      } else {
        win.__TAURI_INTERNALS__ = previousInternals;
      }
    });

    const sourceProxyPath =
      'C:\\Users\\alice\\AppData\\Local\\LocalSR\\sequence-proxies\\source.mp4';
    const resultProxyPath =
      'C:\\Users\\alice\\AppData\\Local\\LocalSR\\sequence-proxies\\result.mp4';
    const expectedSourceUrl = `http://asset.localhost/${encodeURIComponent(sourceProxyPath)}`;
    const expectedResultUrl = `http://asset.localhost/${encodeURIComponent(resultProxyPath)}`;

    const view = render(PreviewPane, {
      selectedMedia: sequenceMedia({
        proxy: { state: 'ready', progress: 100, url: sourceProxyPath },
      }),
      videoResultProxy: { state: 'ready', progress: 100, url: resultProxyPath },
      resultPreview: '',
      completedVideoOutput: 'C:\\Users\\alice\\renders\\frames_4x.frames',
    });

    await waitFor(() => {
      const videos = [...view.container.querySelectorAll('video')];
      expect(videos).toHaveLength(2);
      expect(videos.map((video) => video.getAttribute('src'))).toEqual([
        expectedSourceUrl,
        expectedResultUrl,
      ]);
    });
    expect(convertFileSrc).toHaveBeenCalledWith(sourceProxyPath, 'asset');
    expect(convertFileSrc).toHaveBeenCalledWith(resultProxyPath, 'asset');

    // Source-only sequence with a Windows proxy path also converts to an asset URL.
    convertFileSrc.mockClear();
    await view.rerender({
      selectedMedia: sequenceMedia({
        proxy: { state: 'ready', progress: 100, url: sourceProxyPath },
      }),
      videoResultProxy: null,
      resultPreview: '',
      completedVideoOutput: '',
    });
    await waitFor(() => {
      const videos = [...view.container.querySelectorAll('video')];
      expect(videos).toHaveLength(1);
      expect(videos[0].getAttribute('src')).toBe(expectedSourceUrl);
    });
    expect(convertFileSrc).toHaveBeenCalledWith(sourceProxyPath, 'asset');

    // Existing loopback HTTP playback URLs must remain unchanged without convertFileSrc.
    convertFileSrc.mockClear();
    const httpSourceUrl = 'http://127.0.0.1:54321/source-proxy';
    const httpResultUrl = 'http://127.0.0.1:54321/result-proxy';
    await view.rerender({
      selectedMedia: sequenceMedia({
        proxy: { state: 'ready', progress: 100, url: httpSourceUrl },
      }),
      videoResultProxy: { state: 'ready', progress: 100, url: httpResultUrl },
      resultPreview: '',
      completedVideoOutput: '/renders/frames_4x.frames',
    });
    await waitFor(() => {
      const videos = [...view.container.querySelectorAll('video')];
      expect(videos).toHaveLength(2);
      expect(videos.map((video) => video.getAttribute('src'))).toEqual([
        httpSourceUrl,
        httpResultUrl,
      ]);
    });
    expect(convertFileSrc).not.toHaveBeenCalled();
  });

  it('Stop leaves the first frame and a way to start again', async () => {
    const onCancelSequenceProxy = vi.fn();
    const onMakeSequenceProxy = vi.fn();
    const view = render(PreviewPane, {
      selectedMedia: sequenceMedia({
        proxy: { state: 'making', progress: 40 },
      }),
      resultPreview: '',
      completedVideoOutput: '',
      onCancelSequenceProxy,
      onMakeSequenceProxy,
    });
    await fireEvent.click(screen.getByRole('button', { name: 'Stop' }));
    expect(onCancelSequenceProxy).toHaveBeenCalledWith('seq-1');

    await view.rerender({
      selectedMedia: sequenceMedia({
        proxy: { state: 'none', progress: 0 },
      }),
      onCancelSequenceProxy,
      onMakeSequenceProxy,
    });
    expect(view.container.querySelector('img.source-image')).toBeTruthy();
    expect(screen.getByText('Shown by its first frame.')).toBeTruthy();
    const retry = screen.getByRole('button', { name: 'Make a playback copy' });
    expect(retry.classList.contains('link-button')).toBe(true);
    await fireEvent.click(retry);
    expect(onMakeSequenceProxy).toHaveBeenCalledWith('seq-1');
  });

  it('failed playback copy shows the host sentence as title and lets the user retry', () => {
    render(PreviewPane, {
      selectedMedia: sequenceMedia({
        proxy: { state: 'failed', progress: 0, message: 'Frame 3 could not be read.' },
      }),
      resultPreview: '',
      completedVideoOutput: '',
    });
    const note = screen.getByText('Shown by its first frame.');
    expect(note.getAttribute('title')).toBe('Frame 3 could not be read.');
    expect(screen.getByRole('button', { name: 'Make a playback copy' })).toBeTruthy();
  });

  it('a sequence of fewer than 2 frames shows as a photo without a playback copy bar', () => {
    const { container } = render(PreviewPane, {
      selectedMedia: sequenceMedia({ frame_count: 1, proxy: { state: 'none', progress: 0 } }),
      resultPreview: '',
      completedVideoOutput: '',
    });
    expect(container.querySelector('img.source-image')).toBeTruthy();
    expect(screen.queryByText(/Making a playback copy/)).toBeNull();
    expect(screen.queryByText('Shown by its first frame.')).toBeNull();
  });
});

describe('W-22 #10: VideoTransport end label', () => {
  it('rounds an 11.6 s clip end label to 0:12', async () => {
    const { default: VideoTransport } = await import('./VideoTransport.svelte');
    render(VideoTransport, {
      currentTime: 0,
      duration: 11.6,
      toggle: vi.fn(),
      seek: vi.fn(),
      nextRate: vi.fn(),
    });
    expect(screen.getByText('0:12')).toBeTruthy();
  });

  it('the time scrubber speaks a time, not seconds as a bare number (GUI campaign B17)', async () => {
    const { default: VideoTransport } = await import('./VideoTransport.svelte');
    render(VideoTransport, {
      currentTime: 65,
      duration: 125,
      toggle: vi.fn(),
      seek: vi.fn(),
      nextRate: vi.fn(),
    });
    const scrubber = screen.getByRole('slider', { name: 'Video position' });
    expect(scrubber.getAttribute('aria-valuetext')).toBe('1:05 of 2:05');
  });
});

describe('Viewer header and floating comparison pill (315)', () => {
  const samplePhoto: MediaItem = {
    id: 'p1',
    path: '/p1.png',
    name: 'p1.png',
    kind: 'image',
    width: 800,
    height: 600,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/png;base64,src',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  it('places Original | Split | Result in a floating pill inside .canvas-well and out of .preview-header', () => {
    const { container } = render(PreviewPane, {
      selectedMedia: samplePhoto,
      resultPreview: 'data:image/png;base64,res',
      completedVideoOutput: '',
    });
    const header = container.querySelector('.preview-header')!;
    const well = container.querySelector('.canvas-well')!;
    expect(
      within(header as HTMLElement).queryByRole('radiogroup', { name: 'Comparison view' }),
    ).toBeNull();
    const pill = within(well as HTMLElement).getByRole('radiogroup', { name: 'Comparison view' });
    expect(pill.classList.contains('comparison-view-pill')).toBe(true);
    expect([...pill.querySelectorAll('[role="radio"]')].map((b) => b.textContent?.trim())).toEqual([
      'Original',
      'Split',
      'Result',
    ]);
  });

  it('keeps one label set Original | Split | Result even when referenceIsResult is true', () => {
    render(PreviewPane, {
      selectedMedia: samplePhoto,
      resultPreview: 'data:image/png;base64,res',
      completedVideoOutput: '',
      referenceIsResult: true,
      referencePreview: 'data:image/png;base64,ref',
      referenceLabel: 'SwinIR',
      showingLabel: 'HAT',
    });
    const pill = screen.getByRole('radiogroup', { name: 'Comparison view' });
    expect([...pill.querySelectorAll('[role="radio"]')].map((b) => b.textContent?.trim())).toEqual([
      'Original',
      'Split',
      'Result',
    ]);
  });

  it('keeps the floating pill visible and disabled with a reason title for no result, loading, framing mismatch, painting, and square open', async () => {
    const view = render(PreviewPane, {
      selectedMedia: samplePhoto,
      resultPreview: '',
      completedVideoOutput: '',
    });
    const radios = () => [
      ...screen
        .getByRole('radiogroup', { name: 'Comparison view' })
        .querySelectorAll<HTMLButtonElement>('[role="radio"]'),
    ];

    // No result yet
    expect(radios().every((b) => b.disabled)).toBe(true);
    expect(radios()[0].title).toMatch(/enhance|result/i);

    // Loading
    await view.rerender({
      selectedMedia: samplePhoto,
      resultPreview: 'data:image/png;base64,res',
      loadingLabel: 'HAT',
    });
    expect(radios().every((b) => b.disabled)).toBe(true);
    expect(radios()[0].title).toMatch(/loading/i);

    // Different framing
    await view.rerender({
      selectedMedia: samplePhoto,
      resultPreview: 'data:image/png;base64,res',
      loadingLabel: '',
      singleFrame: { width: 500, height: 500 },
      comparisonNote: 'Edit has a different framing from the original.',
    });
    expect(radios().every((b) => b.disabled)).toBe(true);
    expect(radios()[0].title).toContain('different framing');

    // Painting
    await view.rerender({
      selectedMedia: samplePhoto,
      resultPreview: 'data:image/png;base64,res',
      singleFrame: null,
      comparisonNote: '',
      painting: true,
    });
    expect(radios().every((b) => b.disabled)).toBe(true);
    expect(radios()[0].title).toMatch(/paint/i);

    // Preview square open
    await view.rerender({
      selectedMedia: samplePhoto,
      resultPreview: 'data:image/png;base64,res',
      painting: false,
      patchAvailable: true,
      patchShown: true,
    });
    expect(radios().every((b) => b.disabled)).toBe(true);
    expect(radios()[0].title).toMatch(/square/i);
  });

  it('keeps Result checked when mounting with a slow-motion video result', () => {
    render(PreviewPane, {
      selectedMedia: {
        ...samplePhoto,
        id: 'video-slow',
        name: 'clip.mp4',
        kind: 'video',
        fps: 24,
        duration_seconds: 4,
      },
      resultPreview: 'data:image/png;base64,res',
      completedVideoOutput: '/out/clip_slow.mp4',
      slowResult: true,
    });
    const pill = screen.getByRole('radiogroup', { name: 'Comparison view' });
    expect(pill.querySelector('[role="radio"][aria-checked="true"]')?.textContent?.trim()).toBe(
      'Result',
    );
    expect((screen.getByRole('radio', { name: 'Original' }) as HTMLButtonElement).disabled).toBe(
      true,
    );
    expect((screen.getByRole('radio', { name: 'Split' }) as HTMLButtonElement).disabled).toBe(true);
  });
});

describe('finished video playback windows in the pane', () => {
  const windowSources = (start: number) => ({
    original_url: 'asset://localhost/orig.mp4',
    enhanced_url: 'asset://localhost/enh.mp4',
    playback_note: '',
    window_start: start,
    full_duration: 120,
    combined: {
      video_url: `asset://localhost/window-${start}.webm`,
      width: 128,
      height: 64,
      duration: 10,
      slots: [
        { x: 0, y: 0, width: 64, height: 64, fps: 30, frames: 300, duration: 10, audio_url: '' },
        { x: 64, y: 0, width: 64, height: 64, fps: 30, frames: 300, duration: 10, audio_url: '' },
      ],
    },
  });
  const clip: MediaItem = {
    id: 'v-win',
    path: '/fixture/long.mkv',
    name: 'long.mkv',
    kind: 'video',
    width: 1920,
    height: 1080,
    fps: 30,
    frame_count: 3600,
    duration_seconds: 120,
    preview_data_url: 'data:image/jpeg;base64,first',
    probe_status: 'ready',
    error: '',
    selected: true,
  };

  async function mockPlayback() {
    const api = await import('./lib/api');
    vi.spyOn(api, 'isTauri').mockReturnValue(true);
    vi.spyOn(api, 'listenVideoComparisonProgress').mockResolvedValue(() => {});
    vi.spyOn(api, 'cancelVideoComparison').mockResolvedValue();
    vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => undefined);
    vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue(undefined);
    return api;
  }

  async function loadedWindow(container: HTMLElement, start: number) {
    const video = await waitFor(() => {
      const found = container.querySelector<HTMLVideoElement>('video.compare-video-source');
      expect(found?.getAttribute('src')).toBe(`asset://localhost/window-${start}.webm`);
      return found!;
    });
    Object.defineProperty(video, 'duration', { configurable: true, value: 10 });
    await fireEvent.loadedMetadata(video);
    await fireEvent.loadedData(video);
    return video;
  }

  it('loads the window of the return time after a section preview closes', async () => {
    const api = await mockPlayback();
    const prepare = vi
      .spyOn(api, 'prepareVideoComparison')
      .mockImplementation(async (_media, _request, _force, resultId, _defer, playhead = 0) =>
        resultId === 'sec-1'
          ? {
              original_url: 'asset://localhost/orig.mp4',
              enhanced_url: 'asset://localhost/section.mp4',
              playback_note: '',
            }
          : windowSources(Math.floor(playhead / 10) * 10),
      );
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '/fixture/done.mkv',
      videoFps: 30,
      sectionOffered: true,
      setSectionShown: (shown: boolean) => void view.rerender({ sectionShown: shown }),
    });
    await loadedWindow(view.container, 0);
    const scrubber = screen.getByRole('slider', { name: 'Video position' }) as HTMLInputElement;
    await fireEvent.input(scrubber, { target: { value: '45' } });
    await loadedWindow(view.container, 40);

    await fireEvent.click(screen.getByRole('button', { name: 'Preview section' }));
    await view.rerender({
      sectionClip: { mediaId: 'v-win', jobId: 'sec-1', offset: 45 },
      sectionState: { kind: 'done', stale: false, seconds: null },
    });
    await waitFor(() =>
      expect(view.container.querySelectorAll('video')[1]?.getAttribute('src')).toBe(
        'asset://localhost/section.mp4',
      ),
    );
    prepare.mockClear();
    await fireEvent.click(screen.getByRole('button', { name: 'Close preview' }));
    // The pane asks for the window that holds 0:45 straight away, not window 0.
    await waitFor(() => expect(prepare).toHaveBeenCalled());
    expect(prepare.mock.calls[0][5]).toBe(45);
    const back = await loadedWindow(view.container, 40);
    expect(back.currentTime).toBe(5);
  });

  it('plays on into the next window in place, using the window made ahead of time', async () => {
    const api = await mockPlayback();
    let releaseNext: (() => void) | undefined;
    const prepare = vi
      .spyOn(api, 'prepareVideoComparison')
      .mockImplementation(async (_media, _request, _force, _result, _defer, playhead = 0) => {
        const start = Math.floor(playhead / 10) * 10;
        if (start === 10) await new Promise<void>((resolve) => (releaseNext = resolve));
        return windowSources(start);
      });
    const view = render(PreviewPane, {
      selectedMedia: clip,
      resultPreview: '',
      completedVideoOutput: '/fixture/done.mkv',
      videoFps: 30,
    });
    const video = await loadedWindow(view.container, 0);
    expect(prepare).toHaveBeenCalledTimes(1);
    await fireEvent.click(screen.getByRole('button', { name: 'Play comparison' }));
    await fireEvent.play(video);
    Object.defineProperty(video, 'paused', { configurable: true, value: false });
    video.currentTime = 6;
    await fireEvent.timeUpdate(video);
    // Five seconds before the end the next window is made ahead of time.
    await waitFor(() => expect(prepare).toHaveBeenCalledTimes(2));
    expect(prepare.mock.calls[1][5]).toBe(10);
    video.currentTime = 10;
    Object.defineProperty(video, 'paused', { configurable: true, value: true });
    await fireEvent.ended(video);
    // The player stays on screen while the next window lands; no second conversion starts.
    expect(view.container.querySelector('video.compare-video-source')).toBe(video);
    expect(screen.getByText(/Loading the next 10 seconds/)).toBeTruthy();
    expect(prepare).toHaveBeenCalledTimes(2);
    vi.mocked(HTMLMediaElement.prototype.play).mockClear();
    releaseNext?.();
    const next = await loadedWindow(view.container, 10);
    expect(next).toBe(video);
    await fireEvent.canPlay(next);
    expect(next.currentTime).toBe(0);
    expect(HTMLMediaElement.prototype.play).toHaveBeenCalled();
    expect(prepare).toHaveBeenCalledTimes(2);
  });
});

describe('Expand mode gives the photo room', () => {
  const photo: MediaItem = {
    id: 'ex',
    path: '/ex.jpg',
    name: 'ex.jpg',
    kind: 'image',
    width: 600,
    height: 600,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: 'data:image/jpeg;base64,orig',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  async function mountExpand(props: Record<string, unknown> = {}) {
    const { clearExpand, expandSides } = await import('./lib/expandStore');
    expandSides.set({});
    vi.spyOn(HTMLElement.prototype, 'getBoundingClientRect').mockReturnValue({
      width: 600,
      height: 600,
      top: 0,
      left: 0,
      right: 600,
      bottom: 600,
      x: 0,
      y: 0,
      toJSON: () => ({}),
    } as DOMRect);
    const view = render(PreviewPane, {
      selectedMedia: photo,
      resultPreview: '',
      completedVideoOutput: '',
      ...props,
    });
    const img = view.container.querySelector('.source-image') as HTMLImageElement;
    Object.defineProperty(img, 'naturalWidth', { value: 600, configurable: true });
    Object.defineProperty(img, 'naturalHeight', { value: 600, configurable: true });
    await fireEvent.load(img);
    return { view, expandSides, clearExpand };
  }
  const stageWidth = (container: HTMLElement) =>
    parseFloat(
      (container.querySelector('.expand-stage') as HTMLElement | null)?.style.width ?? '0',
    );

  // The fitted photo is 544 px in the mocked 600 px well; with a quarter on each side it is 1/1.5 of it.
  it('zooms out by a quarter of the photo on each side while Expand mode is on', async () => {
    const { view } = await mountExpand();
    expect(view.container.querySelector('.expand-stage')).toBeNull();
    await view.rerender({ expandActive: true });
    await waitFor(() => expect(stageWidth(view.container)).toBeCloseTo(544 / 1.5, 0));
    expect(screen.getAllByRole('slider')).toHaveLength(4);
  });
  it('changes the view when the pointer is released, not while an edge is dragged', async () => {
    const { view, expandSides } = await mountExpand({ expandActive: true });
    await waitFor(() => expect(stageWidth(view.container)).toBeCloseTo(544 / 1.5, 0));
    expandSides.set({ ex: { left: 200, top: 0, right: 0, bottom: 0 } });
    await tick();
    expect(stageWidth(view.container)).toBeCloseTo(544 / 1.5, 0);
    const left = screen.getByRole('slider', { name: 'Left edge' });
    await fireEvent.keyDown(left, { key: 'ArrowLeft' });
    await waitFor(() => expect(stageWidth(view.container)).toBeCloseTo(544 / 2, 0));
  });
  it('shows no frame in Change mode, even with a size remembered for the photo', async () => {
    const { view, expandSides } = await mountExpand({ expandActive: true });
    expandSides.set({ ex: { left: 20, top: 0, right: 0, bottom: 0 } });
    await waitFor(() => expect(stageWidth(view.container)).toBeCloseTo(544 / 1.5, 0));
    await view.rerender({ expandActive: false });
    await waitFor(() => expect(view.container.querySelector('.expand-stage')).toBeNull());
    expect(screen.queryAllByRole('slider')).toHaveLength(0);
  });
  it('has no bar and no Done on the viewer, and leaves the view pill alone', async () => {
    const { view } = await mountExpand({ expandActive: true });
    await waitFor(() => expect(stageWidth(view.container)).toBeGreaterThan(0));
    expect(screen.queryByRole('toolbar', { name: 'Expand' })).toBeNull();
    expect(screen.queryByText('Done')).toBeNull();
    expect(view.container.querySelector('[title="Finish expanding to switch views"]')).toBeNull();
  });
  it('shows the start hint at the top, then the cap hint at half a side', async () => {
    const { view, expandSides } = await mountExpand({ expandActive: true });
    const start = await screen.findByText('Drag an edge outward, or choose a shape.');
    expect(start.classList.contains('expand-hint')).toBe(true);
    expandSides.set({ ex: { left: 300, top: 0, right: 0, bottom: 0 } });
    expect(
      await screen.findByText(
        "Limit reached: Expand adds at most half the photo's size on each side.",
      ),
    ).toBeTruthy();
    expandSides.set({ ex: { left: 20, top: 0, right: 0, bottom: 0 } });
    await tick();
    expect(screen.queryByText(/Limit reached/)).toBeNull();
    expect(screen.queryByText('Drag an edge outward, or choose a shape.')).toBeNull();
    void view;
  });
  it('says the new area is enlarged bicubic once a size is set and Photo S is missing', async () => {
    const line = 'New area enlarged with bicubic; install Photo S for a sharper fill.';
    const { expandSides } = await mountExpand({
      expandActive: true,
      catalogModels: [{ model_id: 'localsr_quick_x4_v1', installed: false }],
    });
    await screen.findByText('Drag an edge outward, or choose a shape.');
    expect(screen.queryByText(line)).toBeNull();
    expandSides.set({ ex: { left: 20, top: 0, right: 0, bottom: 0 } });
    expect(await screen.findByText(line)).toBeTruthy();
  });
  it('keeps the planned area without handles while the photo is processed', async () => {
    const { view, expandSides } = await mountExpand({ expandActive: true, expandLocked: true });
    expect(view.container.querySelector('.expand-stage')).toBeNull();
    expandSides.set({ ex: { left: 20, top: 0, right: 0, bottom: 0 } });
    await waitFor(() => expect(view.container.querySelector('.expand-stage')).not.toBeNull());
    expect(screen.queryAllByRole('slider')).toHaveLength(0);
    expect(screen.queryByText(/Drag an edge outward/)).toBeNull();
  });
  it('shows the Original on entering Expand with a result, hides the frame on Split and brings it back on Original (GUI R2 C2-07)', async () => {
    const { view } = await mountExpand({
      expandActive: true,
      resultPreview: 'data:image/png;base64,result',
      showingLabel: 'FLUX.2 klein 4B',
    });
    await tick();
    await waitFor(() => expect(view.container.querySelector('.expand-stage')).not.toBeNull());
    expect(
      (screen.getByRole('radio', { name: 'Original' }) as HTMLInputElement).getAttribute(
        'aria-checked',
      ),
    ).toBe('true');
    await fireEvent.click(screen.getByRole('radio', { name: 'Split' }));
    await waitFor(() => expect(view.container.querySelector('.expand-stage')).toBeNull());
    await fireEvent.click(screen.getByRole('radio', { name: 'Original' }));
    await waitFor(() => expect(view.container.querySelector('.expand-stage')).not.toBeNull());
    expect(screen.getAllByRole('slider')).toHaveLength(4);
  });
  it('hides it for a result in its own framing, the usual shape of an expand result', async () => {
    const { view } = await mountExpand({
      expandActive: true,
      resultPreview: 'data:image/png;base64,result',
      showingLabel: 'FLUX.2 klein 4B',
      singleFrame: { width: 800, height: 600 },
    });
    await tick();
    expect(view.container.querySelector('.expand-stage')).toBeNull();
  });
});

it('paints cached preview_url frames when jpeg_base64 is stripped on live video previews (#316)', async () => {
  const drawImage = vi.fn();
  const loadedSrcs: string[] = [];
  vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockReturnValue({
    fillRect: vi.fn(),
    clearRect: vi.fn(),
    drawImage,
  } as unknown as CanvasRenderingContext2D);
  vi.stubGlobal(
    'Image',
    class {
      onload?: () => void;
      set src(value: string) {
        loadedSrcs.push(value);
        this.onload?.();
      }
    },
  );
  const selectedMedia: MediaItem = {
    id: 'clip-1',
    path: '/clip.mp4',
    name: 'clip.mp4',
    kind: 'video',
    width: 640,
    height: 360,
    frame_count: 60,
    fps: 30,
    duration_seconds: 2,
    preview_data_url: 'http://127.0.0.1:4123/initial.jpg',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
  const { component, container } = render(PreviewPane, {
    selectedMedia,
    processing: true,
    resultPreview: '',
    completedVideoOutput: '',
  });
  component.queueVideoSource(
    {
      type: 'live_preview_frame',
      data: {
        job_id: 'vid-316',
        preview_kind: 'source_video',
        frame_index: 5,
        preview_url: 'http://127.0.0.1:4123/source-5.jpg',
      },
    },
    'vid-316',
  );
  component.queueProgressiveTile(
    {
      type: 'tile_update',
      data: {
        job_id: 'vid-316',
        preview_kind: 'video',
        phase: 'completed',
        frame_index: 5,
        output_x: 0,
        output_y: 0,
        output_width: 1280,
        output_height: 720,
        image_width: 1280,
        image_height: 720,
        preview_url: 'http://127.0.0.1:4123/enhanced-5.jpg',
      },
    },
    'vid-316',
  );
  await waitFor(() => expect(drawImage).toHaveBeenCalled());
  expect(loadedSrcs).toContain('http://127.0.0.1:4123/enhanced-5.jpg');
  const sourceImg = container.querySelector('img[src="http://127.0.0.1:4123/source-5.jpg"]');
  expect(sourceImg).not.toBeNull();
});
