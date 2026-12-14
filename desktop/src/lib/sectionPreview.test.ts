import { describe, expect, it, vi } from 'vitest';
import { createSectionPreview, type SectionClip, type SectionRun } from './sectionPreview';
import type { PendingDownloads, PlanStage } from './plan';
import type {
  AppSnapshot,
  JobRecord,
  MediaItem,
  ResultSummary,
  StartBatchInput,
  TaskKind,
  UiSettings,
} from './types';
import type { FrameRange, SectionRange } from './videoSection';

function videoMedia(overrides: Partial<MediaItem> = {}): MediaItem {
  return {
    id: 'clip-1',
    name: 'clip.mp4',
    path: '/videos/clip.mp4',
    kind: 'video',
    width: 1920,
    height: 1080,
    duration_seconds: 10,
    fps: 24,
    frame_count: 240,
    probe_status: 'ready',
    ...overrides,
  } as MediaItem;
}

function makeSettings(overrides: Partial<UiSettings> = {}): UiSettings {
  return {
    task: 'video',
    output_scale: 2,
    deflicker: true,
    ...overrides,
  } as UiSettings;
}

function makeSnapshot(
  jobs: JobRecord[] = [],
  runtime: Partial<AppSnapshot['runtime']> = {},
): AppSnapshot {
  return {
    jobs,
    runtime: {
      active_job_id: '',
      frames_processed: 0,
      total_frames: 0,
      estimated_remaining_seconds: null,
      ...runtime,
    },
  } as unknown as AppSnapshot;
}

function makeJob(overrides: Partial<JobRecord> = {}): JobRecord {
  return {
    id: 'job-1',
    media_id: 'clip-1',
    media_name: 'clip.mp4',
    media_kind: 'video',
    status: 'running',
    progress: 0,
    output_path: '',
    error: '',
    created_at: 1,
    ...overrides,
  } as JobRecord;
}

function makeClipRow(overrides: Partial<ResultSummary> = {}): ResultSummary {
  return {
    job_id: 'job-1',
    available: true,
    section: true,
    ...overrides,
  } as ResultSummary;
}

function makeStartBatchInput(
  ids: string[],
  task: TaskKind,
  batchMode: boolean,
  videoRange: FrameRange | null,
  current: UiSettings,
): StartBatchInput {
  return {
    media_ids: ids,
    task,
    batch_mode: batchMode,
    video_range: videoRange ?? undefined,
    model_id: 'span_photo_x4',
    video_model_id: 'seedvr2_3b',
    fix_stages: [{ model_id: 'scunet_denoise' }],
    step_stages: [{ model_id: 'nafnet_deblur' }],
    deflicker: current.deflicker,
  } as unknown as StartBatchInput;
}

function harness(options?: {
  media?: MediaItem | undefined;
  settings?: UiSettings;
  snapshot?: AppSnapshot;
  preparing?: boolean;
  canPrepare?: boolean;
  downloads?: PendingDownloads;
  sectionClips?: Record<string, ResultSummary[]>;
}) {
  let snapshot = options?.snapshot ?? makeSnapshot();
  let settings = options?.settings ?? makeSettings();
  let selectedMedia: MediaItem | undefined =
    options && 'media' in options ? options.media : videoMedia();
  let startingJob = false;
  const startingJobLog: boolean[] = [];
  let preparing = options?.preparing ?? false;
  let canPrepare = options?.canPrepare ?? false;
  let downloads: PendingDownloads = options?.downloads ?? { stages: [], bytes: 0, left: {} };
  const sectionClips = options?.sectionClips ?? {};

  const startJobs = vi.fn(async (_input: StartBatchInput): Promise<void> => undefined);
  const cancelJobsForMedia = vi.fn(async (_mediaId: string): Promise<void> => undefined);
  const downloadModels = vi.fn(async () => true);
  const waitForPlan = vi.fn(async () => undefined);
  const keepBenchmarkModelsUsed = vi.fn();
  const refresh = vi.fn(async () => undefined);
  const showModal = vi.fn();
  const clearMeasurement = vi.fn();
  const makeStartInput = vi.fn(
    (
      ids: string[],
      task: TaskKind,
      batchMode: boolean,
      videoRange: FrameRange | null = null,
      current: UiSettings = settings,
    ) => makeStartBatchInput(ids, task, batchMode, videoRange, current),
  );
  const sectionKeyFor = (media: MediaItem, range: SectionRange, current: UiSettings): string =>
    JSON.stringify([
      makeStartInput([media.id], current.task as TaskKind, false, null, current),
      range,
    ]);

  const controller = createSectionPreview({
    getSnapshot: () => snapshot,
    getSettings: () => settings,
    getSelectedMedia: () => selectedMedia,
    getStartingJob: () => startingJob,
    setStartingJob: (value) => {
      startingJob = value;
      startingJobLog.push(value);
    },
    getPreparing: () => preparing,
    getCanPrepare: () => canPrepare,
    getDownloads: () => downloads,
    getSectionClips: () => sectionClips,
    sectionKeyFor,
    makeStartInput,
    downloadModels,
    waitForPlan,
    keepBenchmarkModelsUsed,
    refresh,
    showModal,
    clearMeasurement,
    api: { startJobs, cancelJobsForMedia },
  });

  return {
    controller,
    startJobs,
    cancelJobsForMedia,
    downloadModels,
    waitForPlan,
    keepBenchmarkModelsUsed,
    refresh,
    showModal,
    clearMeasurement,
    makeStartInput,
    startingJobLog,
    setSnapshot: (next: AppSnapshot) => {
      snapshot = next;
    },
    setSettings: (next: UiSettings) => {
      settings = next;
    },
    setSelectedMedia: (next: MediaItem | undefined) => {
      selectedMedia = next;
    },
    setPreparing: (next: boolean) => {
      preparing = next;
    },
    setCanPrepare: (next: boolean) => {
      canPrepare = next;
    },
    setDownloads: (next: PendingDownloads) => {
      downloads = next;
    },
    getStartingJob: () => startingJob,
  };
}

describe('sectionPreview controller', () => {
  describe('range selection and offering', () => {
    it('stores per-media ranges and resolves the selected video range', () => {
      const h = harness();
      const first = videoMedia({ id: 'clip-1' });
      const second = videoMedia({ id: 'clip-2' });

      expect(h.controller.rangeFor(h.controller.getRanges(), first)).toBeUndefined();

      h.controller.setRange('clip-1', { start: 2, end: 7 });
      h.controller.setRange('clip-2', { start: 10, end: 15 });

      expect(h.controller.rangeFor(h.controller.getRanges(), first)).toEqual({ start: 2, end: 7 });
      expect(h.controller.rangeFor(h.controller.getRanges(), second)).toEqual({
        start: 10,
        end: 15,
      });
      expect(h.controller.rangeFor(h.controller.getRanges(), undefined)).toBeUndefined();

      h.controller.setRange('clip-1', { start: 4, end: 9 });
      expect(h.controller.rangeFor(h.controller.getRanges(), first)).toEqual({ start: 4, end: 9 });
      expect(h.controller.rangeFor(h.controller.getRanges(), second)).toEqual({
        start: 10,
        end: 15,
      });
    });

    it('offers section preview only for ready videos with positive frame count and fps in video task', () => {
      const h = harness();
      const settings = makeSettings({ task: 'video' });

      expect(h.controller.isOffered(videoMedia(), settings)).toBe(true);
      expect(h.controller.isOffered(videoMedia(), makeSettings({ task: 'upscale' }))).toBe(false);
      expect(h.controller.isOffered(videoMedia({ kind: 'image' }), settings)).toBe(false);
      expect(h.controller.isOffered(videoMedia({ probe_status: 'pending' }), settings)).toBe(false);
      expect(h.controller.isOffered(videoMedia({ frame_count: 0 }), settings)).toBe(false);
      expect(h.controller.isOffered(videoMedia({ fps: 0 }), settings)).toBe(false);
      expect(h.controller.isOffered(undefined, settings)).toBe(false);
    });
  });

  describe('start and cancel', () => {
    it('starts a section job with its frame range, toggles startingJob, and records the new job id', async () => {
      const existing = makeJob({ id: 'old-job', status: 'completed' });
      const h = harness({ snapshot: makeSnapshot([existing]) });
      h.controller.setShown(true);
      h.controller.setRange('clip-1', { start: 0, end: 5 });

      h.refresh.mockImplementationOnce(async () => {
        h.setSnapshot(makeSnapshot([existing, makeJob({ id: 'section-1', status: 'running' })]));
      });

      await h.controller.start();

      expect(h.startingJobLog).toEqual([true, false]);
      expect(h.getStartingJob()).toBe(false);
      expect(h.clearMeasurement).toHaveBeenCalledTimes(1);
      expect(h.startJobs).toHaveBeenCalledTimes(1);
      expect(h.startJobs.mock.calls[0][0].video_range).toEqual({
        start_frame: 0,
        end_frame: 120,
      });
      expect(h.keepBenchmarkModelsUsed).toHaveBeenCalledWith([
        'span_photo_x4',
        'seedvr2_3b',
        'scunet_denoise',
        'nafnet_deblur',
      ]);
      expect(h.controller.getRun()).toMatchObject({
        mediaId: 'clip-1',
        jobId: 'section-1',
        frames: { start_frame: 0, end_frame: 120 },
        failure: '',
        before: ['old-job'],
      });
    });

    it('guards against missing range, preparing, or non-video media', async () => {
      const h = harness();
      h.controller.setShown(true);
      await h.controller.start();
      expect(h.startJobs).not.toHaveBeenCalled();

      h.controller.setRange('clip-1', { start: 0, end: 5 });
      h.setPreparing(true);
      await h.controller.start();
      expect(h.startJobs).not.toHaveBeenCalled();

      h.setPreparing(false);
      h.setSelectedMedia(videoMedia({ kind: 'image' }));
      await h.controller.start();
      expect(h.startJobs).not.toHaveBeenCalled();
    });

    it('downloads missing models before starting and aborts if the preview closes mid-download', async () => {
      const stage = {
        model: { model_id: 'span_photo_x4', installed: false, automated_download_allowed: true },
      } as unknown as PlanStage;
      const h = harness({
        canPrepare: true,
        downloads: { stages: [stage], bytes: 1024, left: {} },
      });
      h.controller.setShown(true);
      h.controller.setRange('clip-1', { start: 0, end: 5 });
      h.downloadModels.mockImplementationOnce(async () => {
        h.controller.setShown(false);
        return true;
      });

      await h.controller.start();

      expect(h.downloadModels).toHaveBeenCalledWith([stage.model], 'preview');
      expect(h.waitForPlan).toHaveBeenCalledTimes(1);
      expect(h.startJobs).not.toHaveBeenCalled();
    });

    it('records stripped host error on start failure and still clears startingJob', async () => {
      const h = harness();
      h.controller.setShown(true);
      h.controller.setRange('clip-1', { start: 0, end: 5 });
      h.startJobs.mockRejectedValueOnce(new Error('Range exceeds video length.'));

      await h.controller.start();

      expect(h.startingJobLog).toEqual([true, false]);
      expect(h.controller.getRun()?.failure).toBe('Range exceeds video length.');
      expect(h.controller.failureFor(h.controller.getRun(), undefined)).toBe(
        'Range exceeds video length.',
      );
    });

    it('resolves a delayed job id once snapshot.jobs includes the new job', () => {
      const h = harness();
      const run: SectionRun = {
        mediaId: 'clip-1',
        jobId: '',
        frames: { start_frame: 0, end_frame: 120 },
        key: 'k1',
        failure: '',
        before: ['old-1'],
      };
      const snapshot = makeSnapshot([
        makeJob({ id: 'old-1', media_id: 'clip-1' }),
        makeJob({ id: 'other-1', media_id: 'clip-2' }),
        makeJob({ id: 'new-1', media_id: 'clip-1' }),
      ]);

      expect(h.controller.resolveJobId(run, snapshot)).toEqual({ ...run, jobId: 'new-1' });
      expect(
        h.controller.resolveJobId(
          run,
          makeSnapshot([makeJob({ id: 'old-1', media_id: 'clip-1' })]),
        ),
      ).toBeNull();
    });

    it('stops the active preview run, suppresses failure text, and reports cancel errors to showModal', async () => {
      const h = harness();
      h.controller.setShown(true);
      h.controller.setRange('clip-1', { start: 0, end: 5 });
      h.refresh.mockImplementationOnce(async () => {
        h.setSnapshot(makeSnapshot([makeJob({ id: 'section-1', status: 'running' })]));
      });
      await h.controller.start();

      await h.controller.stop();
      expect(h.cancelJobsForMedia).toHaveBeenCalledWith('clip-1');
      expect(h.controller.getRun()?.stopped).toBe(true);
      expect(
        h.controller.failureFor(
          h.controller.getRun(),
          makeJob({ id: 'section-1', status: 'cancelled', error: 'Cancelled' }),
        ),
      ).toBe('');

      h.cancelJobsForMedia.mockRejectedValueOnce(new Error('IPC unavailable'));
      await h.controller.stop();
      expect(h.showModal).toHaveBeenCalledWith(
        'Could not stop the preview',
        'Error: IPC unavailable',
      );
    });

    it('distinguishes the preview job from other busy jobs', () => {
      const h = harness();
      const ownRun: SectionRun = {
        mediaId: 'clip-1',
        jobId: 'section-1',
        frames: { start_frame: 0, end_frame: 120 },
        key: 'k1',
        failure: '',
        before: [],
      };
      const ownActive = makeSnapshot([makeJob({ id: 'section-1', media_id: 'clip-1' })], {
        active_job_id: 'section-1',
      });
      const otherActive = makeSnapshot([makeJob({ id: 'other-1', media_id: 'clip-2' })], {
        active_job_id: 'other-1',
      });

      expect(h.controller.isOtherJobBusy(ownRun, ownActive, false)).toBe(false);
      expect(h.controller.isOtherJobBusy(ownRun, otherActive, false)).toBe(true);
      expect(h.controller.isOtherJobBusy(null, makeSnapshot(), true)).toBe(true);
      expect(h.controller.isOtherJobBusy(ownRun, makeSnapshot(), true)).toBe(false);
    });
  });

  describe('stale-key invalidation and phase state', () => {
    it('marks a finished clip stale when settings or range change, and fresh when matching', () => {
      const h = harness();
      const media = videoMedia({ id: 'clip-1', fps: 24, duration_seconds: 10 });
      const initialSettings = makeSettings({ deflicker: true });
      const initialRange: SectionRange = { start: 2, end: 7 };
      h.controller.setRange('clip-1', initialRange);

      const initialKey = h.controller.keyNow(
        true,
        { mediaId: 'clip-1', jobId: 'section-1', key: '', offset: 2 },
        media,
        h.controller.getRanges(),
        initialSettings,
      );
      const run: SectionRun = {
        mediaId: 'clip-1',
        jobId: 'section-1',
        frames: { start_frame: 48, end_frame: 168 },
        key: initialKey,
        failure: '',
        before: [],
      };
      const clip: SectionClip = h.controller.clipFromRow(
        run,
        makeClipRow({ job_id: 'section-1' }),
        media,
      );
      expect(clip).toEqual({
        mediaId: 'clip-1',
        jobId: 'section-1',
        key: initialKey,
        offset: 2,
      });

      const phaseFor = (on: boolean, currentSettings: UiSettings, range: SectionRange) => {
        h.controller.setRange('clip-1', range);
        const keyNow = h.controller.keyNow(
          on,
          clip,
          media,
          h.controller.getRanges(),
          currentSettings,
        );
        return h.controller.stateFor({
          hasNothingToRun: false,
          nothingToRunReason: '',
          sectionRunning: false,
          snapshot: makeSnapshot(),
          sectionRun: run,
          sectionFailure: '',
          sectionOpenClip: h.controller.openClipFor(clip, media),
          sectionKeyNow: keyNow,
          canPrepare: false,
          downloads: { stages: [], bytes: 0, left: {} },
          sectionRangeNow: range,
          selectedMedia: media,
          startSeconds: 60,
        });
      };

      // Matching settings and range -> fresh clip.
      expect(phaseFor(true, initialSettings, initialRange)).toEqual({
        kind: 'done',
        stale: false,
        seconds: 30,
      });

      // Settings change -> stale.
      expect(phaseFor(true, makeSettings({ deflicker: false }), initialRange)).toEqual({
        kind: 'done',
        stale: true,
        seconds: 30,
      });

      // Range change -> stale.
      expect(phaseFor(true, initialSettings, { start: 3, end: 8 })).toEqual({
        kind: 'done',
        stale: true,
        seconds: 30,
      });

      // Closed preview -> keyNow is empty, not stale.
      expect(phaseFor(false, makeSettings({ deflicker: false }), initialRange)).toEqual({
        kind: 'done',
        stale: false,
        seconds: 30,
      });
    });

    it('hides the clip when another video is selected and reports running progress', () => {
      const h = harness();
      const media = videoMedia({ id: 'clip-1' });
      const other = videoMedia({ id: 'clip-2' });
      const clip: SectionClip = { mediaId: 'clip-1', jobId: 'section-1', key: 'k', offset: 0 };

      expect(h.controller.openClipFor(clip, media)).toEqual(clip);
      expect(h.controller.openClipFor(clip, other)).toBeNull();

      const run: SectionRun = {
        mediaId: 'clip-1',
        jobId: 'section-1',
        frames: { start_frame: 0, end_frame: 120 },
        key: 'k',
        failure: '',
        before: [],
      };
      const snapshot = makeSnapshot([makeJob({ id: 'section-1', status: 'running' })], {
        active_job_id: 'section-1',
        frames_processed: 34,
        total_frames: 125,
        estimated_remaining_seconds: 20,
      });

      expect(
        h.controller.stateFor({
          hasNothingToRun: false,
          nothingToRunReason: '',
          sectionRunning: true,
          snapshot,
          sectionRun: run,
          sectionFailure: '',
          sectionOpenClip: null,
          sectionKeyNow: '',
          canPrepare: false,
          downloads: { stages: [], bytes: 0, left: {} },
          sectionRangeNow: { start: 0, end: 5 },
          selectedMedia: media,
          startSeconds: 60,
        }),
      ).toEqual({
        kind: 'running',
        frame: 34,
        frames: 125,
        seconds: 20,
      });
    });
  });

  describe('reset (end)', () => {
    it('cancels a running section and clears both run and clip', async () => {
      const h = harness();
      h.controller.setShown(true);
      h.controller.setRange('clip-1', { start: 0, end: 5 });
      h.refresh.mockImplementationOnce(async () => {
        h.setSnapshot(makeSnapshot([makeJob({ id: 'section-1', status: 'running' })]));
      });
      await h.controller.start();

      h.controller.end();

      expect(h.cancelJobsForMedia).toHaveBeenCalledWith('clip-1');
      expect(h.controller.getRun()).toBeNull();
      expect(h.controller.getClip()).toBeNull();
    });

    it('clears a finished clip without cancelling and ignores empty reset', () => {
      const h = harness();
      h.controller.end();
      expect(h.cancelJobsForMedia).not.toHaveBeenCalled();

      const run: SectionRun = {
        mediaId: 'clip-1',
        jobId: 'section-1',
        frames: { start_frame: 0, end_frame: 120 },
        key: 'k1',
        failure: '',
        before: [],
      };
      const clipRow = makeClipRow({ job_id: 'section-1' });
      const completedJob = makeJob({ id: 'section-1', status: 'completed' });
      const hDone = harness({
        snapshot: makeSnapshot([completedJob]),
        sectionClips: { 'clip-1': [clipRow] },
      });
      hDone.controller.setRun(run);
      hDone.controller.setClip(hDone.controller.clipFromRow(run, clipRow, videoMedia()));

      hDone.controller.end();

      expect(hDone.cancelJobsForMedia).not.toHaveBeenCalled();
      expect(hDone.controller.getRun()).toBeNull();
      expect(hDone.controller.getClip()).toBeNull();
    });

    it('does not resurrect a cleared run if start resolves after end()', async () => {
      let releaseStart!: () => void;
      const h = harness();
      h.controller.setShown(true);
      h.controller.setRange('clip-1', { start: 0, end: 5 });
      h.startJobs.mockImplementationOnce(
        () =>
          new Promise<void>((resolve) => {
            releaseStart = resolve;
          }),
      );
      h.refresh.mockImplementationOnce(async () => {
        h.setSnapshot(makeSnapshot([makeJob({ id: 'section-1', status: 'running' })]));
      });

      const pending = h.controller.start();
      await Promise.resolve();
      h.controller.end();
      releaseStart();
      await pending;

      expect(h.controller.getRun()).toBeNull();
      expect(h.getStartingJob()).toBe(false);
    });
  });
});
