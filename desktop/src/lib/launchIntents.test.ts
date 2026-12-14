import { describe, expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { autoStartVerdict, type AutoStartVerdictInput } from './launchIntents';
import type { MediaItem } from './types';

function makeMedia(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    id: 'm1',
    path: '/tmp/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 100,
    height: 100,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    has_audio: false,
    selected: true,
    probe_status: 'ready',
    error: '',
    ...overrides,
  };
}

function makeInput(overrides: Partial<AutoStartVerdictInput> = {}): AutoStartVerdictInput {
  const base = demoSnapshot();
  const snapshot = {
    ...base,
    capabilities: {
      ...base.capabilities,
      system_ram_total: 16_000_000_000,
    },
    runtime: {
      ...base.runtime,
      worker: 'ready' as const,
      active_job_id: '',
    },
    media: [makeMedia()],
  };
  return {
    ids: ['m1'],
    snapshot,
    task: 'upscale',
    ffmpegNotice: false,
    modelReady: true,
    hdrModelCompatible: true,
    fixesReady: true,
    interpolationReady: true,
    stepsReady: true,
    ...overrides,
  };
}

describe('autoStartVerdict', () => {
  it('returns ready when capabilities, media, worker, task, and readiness flags all pass', () => {
    expect(autoStartVerdict(makeInput())).toEqual({ verdict: 'ready' });
  });

  it('waits when system RAM is 0 and the configured device is not listed yet', () => {
    const input = makeInput();
    input.snapshot = {
      ...input.snapshot,
      capabilities: { ...input.snapshot.capabilities, system_ram_total: 0, devices: [] },
      settings: { ...input.snapshot.settings, device_id: 'gpu0' },
    };
    expect(autoStartVerdict(input)).toEqual({ verdict: 'wait' });
  });

  it('returns missing when not every requested id is in the media list', () => {
    expect(autoStartVerdict(makeInput({ ids: ['m1', 'm2'] }))).toEqual({ verdict: 'missing' });
  });

  it('waits while any requested media item is still pending probe', () => {
    const input = makeInput();
    input.snapshot = {
      ...input.snapshot,
      media: [makeMedia({ id: 'm1', probe_status: 'pending' })],
    };
    expect(autoStartVerdict(input)).toEqual({ verdict: 'wait' });
  });

  it('drops with a modal notice on failed probe when ffmpegNotice is absent, and silently when present', () => {
    const failedInput = makeInput();
    failedInput.snapshot = {
      ...failedInput.snapshot,
      media: [makeMedia({ id: 'm1', probe_status: 'failed' })],
    };

    expect(autoStartVerdict(failedInput)).toEqual({
      verdict: 'drop',
      notice: {
        title: 'Could not inspect requested media',
        message: 'At least one file could not be read, so automatic processing was cancelled.',
      },
    });

    expect(autoStartVerdict({ ...failedInput, ffmpegNotice: true })).toEqual({
      verdict: 'drop',
    });
  });

  it('drops with a modal notice when requested media mixes images and videos', () => {
    const input = makeInput({ ids: ['img1', 'vid1'] });
    input.snapshot = {
      ...input.snapshot,
      media: [
        makeMedia({ id: 'img1', kind: 'image' }),
        makeMedia({ id: 'vid1', kind: 'video', name: 'clip.mp4', path: '/tmp/clip.mp4' }),
      ],
    };
    expect(autoStartVerdict(input)).toEqual({
      verdict: 'drop',
      notice: {
        title: 'Mixed media needs two runs',
        message:
          'Images and videos use different tasks. They remain in the media list; choose one type and start it from LocalSR.',
      },
    });
  });

  it('drops with a modal notice when the task kind does not match the media kind', () => {
    expect(autoStartVerdict(makeInput({ task: 'video' }))).toEqual({
      verdict: 'drop',
      notice: {
        title: 'Task does not match the requested media',
        message:
          'The files remain in LocalSR. Choose a compatible task or recipe, then start them manually.',
      },
    });
  });

  it('waits whenever any readiness gate fails', () => {
    expect(autoStartVerdict(makeInput({ task: '' }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ modelReady: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ hdrModelCompatible: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ fixesReady: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ interpolationReady: false }))).toEqual({ verdict: 'wait' });
    expect(autoStartVerdict(makeInput({ stepsReady: false }))).toEqual({ verdict: 'wait' });

    const activeJob = makeInput();
    activeJob.snapshot = {
      ...activeJob.snapshot,
      runtime: { ...activeJob.snapshot.runtime, active_job_id: 'job-1' },
    };
    expect(autoStartVerdict(activeJob)).toEqual({ verdict: 'wait' });

    const startingWorker = makeInput();
    startingWorker.snapshot = {
      ...startingWorker.snapshot,
      runtime: { ...startingWorker.snapshot.runtime, worker: 'starting' },
    };
    expect(autoStartVerdict(startingWorker)).toEqual({ verdict: 'wait' });
  });
});
