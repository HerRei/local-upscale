// @vitest-environment jsdom
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/svelte';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import PreviewPane from './PreviewPane.svelte';
import * as api from './lib/api';
import type { MediaItem, VideoComparisonProgress, VideoComparisonSources } from './lib/types';

vi.mock('./lib/api', () => ({
  isTauri: () => true,
  prepareVideoComparison: vi.fn(),
  cancelVideoComparison: vi.fn(async () => {}),
  listenVideoComparisonProgress: vi.fn(),
  resolveSequenceProxyUrl: (source: string) => source,
}));
let progress: (data: VideoComparisonProgress) => void;
const unlisten = vi.fn();
beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(api.listenVideoComparisonProgress).mockImplementation(async (callback) => {
    progress = callback;
    return unlisten;
  });
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(HTMLMediaElement.prototype, 'load').mockImplementation(() => {});
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function video(id: string): MediaItem {
  return {
    id,
    path: `/${id}.avi`,
    name: `${id}.avi`,
    kind: 'video',
    width: 176,
    height: 144,
    frame_count: 30,
    fps: 25,
    duration_seconds: 1.2,
    preview_data_url: 'data:image/jpeg;base64,source',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
}
function pending<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}
function show(id = 'a') {
  return render(PreviewPane, {
    selectedMedia: video(id),
    resultPreview: '',
    completedVideoOutput: `/${id}-result.mp4`,
  });
}

it('defers playback conversion during a video run and starts it after the run', async () => {
  vi.mocked(api.prepareVideoComparison)
    .mockRejectedValueOnce(
      'This video needs a playback conversion. It will load when the current video is done.',
    )
    .mockResolvedValueOnce({ original_url: 'converted', enhanced_url: 'result' });
  const view = render(PreviewPane, {
    selectedMedia: video('a'),
    resultPreview: '',
    completedVideoOutput: '/result.mp4',
    videoEngineBusy: true,
  });
  await waitFor(() =>
    expect(screen.getByRole('status').textContent?.trim()).toBe(
      'Playback loads when the current video is done.',
    ),
  );
  expect(screen.queryByRole('alert')).toBeNull();
  expect(screen.queryByRole('button', { name: /Retry|Try again/ })).toBeNull();
  expect(vi.mocked(api.prepareVideoComparison).mock.calls[0][4]).toBe(true);
  await view.rerender({ videoEngineBusy: false });
  await waitFor(() =>
    expect(view.container.querySelector('video')?.getAttribute('src')).toBe('converted'),
  );
  expect(screen.queryByText('Playback loads when the current video is done.')).toBeNull();
  expect(api.prepareVideoComparison).toHaveBeenCalledTimes(2);
});

it('shows real conversion progress and ignores the previous selection when switching back', async () => {
  const first = pending<VideoComparisonSources>();
  const second = pending<VideoComparisonSources>();
  const third = pending<VideoComparisonSources>();
  vi.mocked(api.prepareVideoComparison)
    .mockReturnValueOnce(first.promise)
    .mockReturnValueOnce(second.promise)
    .mockReturnValueOnce(third.promise);
  const view = show();
  await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalledTimes(1));
  const oldRequest = vi.mocked(api.prepareVideoComparison).mock.calls[0][1];
  progress({
    request_id: oldRequest,
    media_id: 'a',
    stage: 'Converting video for playback',
    frame: 12,
    total: 30,
    elapsed_seconds: 2,
  });
  await waitFor(() => expect(screen.getByRole('status').textContent).toContain('12 / ~30 frames'));
  await view.rerender({ selectedMedia: video('b'), completedVideoOutput: '/b-result.mp4' });
  await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalledTimes(2));
  expect(api.cancelVideoComparison).toHaveBeenCalledWith(oldRequest);
  await view.rerender({ selectedMedia: video('a'), completedVideoOutput: '/a-result.mp4' });
  await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalledTimes(3));
  progress({
    request_id: oldRequest,
    media_id: 'a',
    stage: 'STALE',
    frame: 30,
    total: 30,
    elapsed_seconds: 6,
  });
  first.resolve({ original_url: 'stale-a', enhanced_url: 'stale-result' });
  second.resolve({ original_url: 'stale-b', enhanced_url: 'stale-result-b' });
  await Promise.resolve();
  expect(view.container.textContent).not.toContain('STALE');
  expect(view.container.querySelector('video')).toBeNull();
  third.resolve({
    original_url: 'current-a',
    enhanced_url: 'current-result',
    playback_note: 'Compatible SDR playback copy',
  });
  await waitFor(() =>
    expect(view.container.querySelector('video')?.getAttribute('src')).toBe('current-a'),
  );
  expect(screen.getByText('Compatible SDR playback copy')).toBeTruthy();
  view.unmount();
  await waitFor(() => expect(unlisten).toHaveBeenCalled());
});

it('cancels preparation without replacing the selection with its late completion', async () => {
  const work = pending<VideoComparisonSources>();
  vi.mocked(api.prepareVideoComparison).mockReturnValue(work.promise);
  const view = show();
  await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalledTimes(1));
  await fireEvent.click(screen.getByRole('button', { name: 'Cancel preview' }));
  expect(api.cancelVideoComparison).toHaveBeenCalled();
  work.resolve({ original_url: 'late', enhanced_url: 'late' });
  await waitFor(() =>
    expect(screen.getByRole('alert').textContent).toContain(
      'Stopped making the playback copy. The saved file is not affected.',
    ),
  );
  expect(view.container.querySelector('video')).toBeNull();
  vi.mocked(api.prepareVideoComparison).mockResolvedValueOnce({
    original_url: 'retry-source',
    enhanced_url: 'retry-export',
  });
  await fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
  await waitFor(() =>
    expect(view.container.querySelector('video')?.getAttribute('src')).toBe('retry-source'),
  );
  expect(api.prepareVideoComparison).toHaveBeenCalledTimes(2);
});

it('converts an unsupported native codec once without a retry loop', async () => {
  vi.mocked(api.prepareVideoComparison)
    .mockResolvedValueOnce({ original_url: 'native.mov', enhanced_url: 'export.mp4' })
    .mockResolvedValueOnce({
      original_url: 'proxy-original.mp4',
      enhanced_url: 'proxy-export.mp4',
    });
  const view = show();
  await waitFor(() => expect(view.container.querySelectorAll('video')).toHaveLength(2));
  let element = view.container.querySelectorAll('video')[0];
  Object.defineProperty(element, 'error', { value: { code: 4 } });
  await fireEvent.error(element);
  await waitFor(() => expect(api.prepareVideoComparison).toHaveBeenCalledTimes(2));
  expect(vi.mocked(api.prepareVideoComparison).mock.calls[1][2]).toBe(true);
  await waitFor(() =>
    expect(view.container.querySelector('video')?.getAttribute('src')).toBe('proxy-original.mp4'),
  );
  element = view.container.querySelectorAll('video')[0];
  Object.defineProperty(element, 'error', { value: { code: 4 } });
  await fireEvent.error(element);
  expect(api.prepareVideoComparison).toHaveBeenCalledTimes(2);
  expect(screen.getByRole('alert').textContent).toContain('could not be loaded in this player');
});

it('requests the chosen video result and the original by job id', async () => {
  vi.mocked(api.prepareVideoComparison).mockResolvedValue({
    original_url: 'source',
    enhanced_url: 'result',
  });
  const view = render(PreviewPane, {
    selectedMedia: video('a'),
    resultPreview: '',
    completedVideoOutput: '/first.mp4',
    videoResultId: 'first',
  });
  await waitFor(() =>
    expect(api.prepareVideoComparison).toHaveBeenCalledWith(
      'a',
      expect.any(String),
      false,
      'first',
    ),
  );
  await view.rerender({ completedVideoOutput: '/second.mp4', videoResultId: 'second' });
  await waitFor(() =>
    expect(api.prepareVideoComparison).toHaveBeenCalledWith(
      'a',
      expect.any(String),
      false,
      'second',
    ),
  );
  await view.rerender({ completedVideoOutput: '', videoResultId: '' });
  await waitFor(() =>
    expect(api.prepareVideoComparison).toHaveBeenCalledWith('a', expect.any(String), false, ''),
  );
});

it('shows real playback errors in an overlaid InlineMessage with a plain summary and Copy details', async () => {
  const writeText = vi.fn(async () => undefined);
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText },
  });
  vi.mocked(api.prepareVideoComparison).mockRejectedValueOnce(new Error('ffmpeg exited 1'));
  const view = show();
  const banner = await waitFor(() => {
    const el = view.container.querySelector('.video-comparison-load-error.inline-message');
    if (!el) throw new Error('waiting for banner');
    return el as HTMLElement;
  });
  expect(banner.getAttribute('role')).toBe('alert');
  const btn = screen.getByRole('button', { name: 'Try again' });
  const copy = screen.getByRole('button', { name: 'Copy details' });
  expect(banner.textContent).toContain('Completed video comparison is unavailable.');
  expect(banner.textContent).not.toContain('Error:');
  expect(banner.textContent).not.toContain('ffmpeg exited 1');
  expect(banner.contains(btn)).toBe(true);
  expect(banner.contains(copy)).toBe(true);
  await fireEvent.click(copy);
  expect(writeText).toHaveBeenCalledWith(expect.stringContaining('ffmpeg exited 1'));
});

it('shows a plain summary for source video load errors and keeps the raw Error in Copy details', async () => {
  const writeText = vi.fn(async () => undefined);
  Object.defineProperty(navigator, 'clipboard', {
    configurable: true,
    value: { writeText },
  });
  vi.mocked(api.prepareVideoComparison).mockRejectedValueOnce(
    new Error('No video playback fixture for this request'),
  );
  const view = render(PreviewPane, {
    selectedMedia: video('a'),
    resultPreview: '',
    completedVideoOutput: '',
    videoResultId: '',
  });
  const banner = await waitFor(() => {
    const el = view.container.querySelector('.video-comparison-load-error.inline-message');
    if (!el) throw new Error('waiting for banner');
    return el as HTMLElement;
  });
  expect(banner.textContent).toContain('Video playback is unavailable.');
  expect(banner.textContent).not.toContain('Error:');
  expect(banner.textContent).not.toContain('No video playback fixture');
  await fireEvent.click(screen.getByRole('button', { name: 'Copy details' }));
  expect(writeText).toHaveBeenCalledWith(
    expect.stringContaining('No video playback fixture for this request'),
  );
});

it('does not request video comparison or show a missing-file error for an image sequence folder', async () => {
  vi.mocked(api.prepareVideoComparison).mockRejectedValue(
    new Error("this result's file is no longer available"),
  );
  const view = render(PreviewPane, {
    selectedMedia: video('a'),
    resultPreview: '',
    completedVideoOutput: '/out/clip_x2.frames',
    videoResultId: 'seq-1',
    comparisonNote: 'An image sequence is shown by its first frame.',
  });
  await new Promise((resolve) => setTimeout(resolve, 20));
  expect(api.prepareVideoComparison).not.toHaveBeenCalled();
  expect(view.container.querySelector('.viewer-banner.error')).toBeNull();
  expect(screen.queryByRole('button', { name: 'Try again' })).toBeNull();
  expect(view.container.querySelector('.comparison-note')?.textContent?.trim()).toBe(
    'An image sequence is shown by its first frame.',
  );
});

it.each(['', '/out/frames_x2.mp4'])(
  'does not ask to play an image sequence source (finished output %j)',
  async (output) => {
    vi.mocked(api.prepareVideoComparison).mockRejectedValue(
      new Error('the original or enhanced video is no longer available'),
    );
    const view = render(PreviewPane, {
      selectedMedia: { ...video('s'), path: '/shots/frames', name: 'frames', image_sequence: true },
      resultPreview: '',
      completedVideoOutput: output,
      videoResultId: output ? 'job-s' : '',
    });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(api.prepareVideoComparison).not.toHaveBeenCalled();
    expect(view.container.querySelector('.viewer-banner.error')).toBeNull();
  },
);
