/**
 * Controller for the video section preview (S41): tracks per-video ranges, the active preview run
 * and completed preview clip, derives bar phase and busy/stale flags, and runs start/stop/reset
 * against the host API. Window state only; never persisted.
 */
import * as api from './api';
import { formatBytes } from './format';
import { translate } from './i18n';
import { plainError } from './plainError';
import { measurementAnnouncement } from './improveEstimate';
import { stageTargets, type PendingDownloads, type StageTarget } from './plan';
import type {
  AppSnapshot,
  JobRecord,
  MediaItem,
  ResultSummary,
  StartBatchInput,
  TaskKind,
  UiSettings,
} from './types';
import {
  sectionEstimate,
  sectionPhase,
  sequenceFps,
  sequenceFrameRange,
  type FrameRange,
  type SectionPhase,
  type SectionRange,
} from './videoSection';

/** The run of the preview: one job of this video with a frame range. */
export interface SectionRun {
  mediaId: string;
  jobId: string;
  frames: FrameRange;
  key: string;
  failure: string;
  /** The ids of the jobs there were before it started: its own is the first new one of its video. */
  before: string[];
  /** Stop was pressed: the job winds down and nothing of it shows. */
  stopped?: boolean;
}

/** The clip on show: made by `jobId` from the settings and range of `key`, starting `offset` seconds into the video. */
export interface SectionClip {
  mediaId: string;
  jobId: string;
  key: string;
  offset: number;
}

interface SectionPreviewApi {
  startJobs(input: StartBatchInput): Promise<unknown>;
  cancelJobsForMedia(mediaId: string): Promise<unknown>;
}

interface SectionPreviewDeps {
  getSnapshot: () => AppSnapshot;
  getSettings: () => UiSettings;
  getSelectedMedia: () => MediaItem | undefined;
  getStartingJob: () => boolean;
  setStartingJob: (value: boolean) => void;
  getPreparing: () => boolean;
  getCanPrepare: () => boolean;
  getDownloads: () => PendingDownloads;
  getShown?: () => boolean;
  setShown?: (shown: boolean) => void;
  getRanges?: () => Record<string, SectionRange>;
  setRanges?: (ranges: Record<string, SectionRange>) => void;
  getRun?: () => SectionRun | null;
  setRun?: (run: SectionRun | null) => void;
  getClip?: () => SectionClip | null;
  setClip?: (clip: SectionClip | null) => void;
  getSectionClips?: () => Record<string, ResultSummary[]>;
  getBulkKeys?: () => { loaded: string; desired: string };
  getSectionRunning?: () => boolean;
  sectionKeyFor: (media: MediaItem, range: SectionRange, current: UiSettings) => string;
  makeStartInput: (
    ids: string[],
    task: TaskKind,
    batchMode: boolean,
    videoRange: FrameRange | null,
    current?: UiSettings,
  ) => StartBatchInput;
  downloadModels: (models: StageTarget[], thenText: string) => Promise<boolean>;
  waitForPlan: () => Promise<void>;
  keepBenchmarkModelsUsed: (ids: (string | undefined)[]) => void;
  refresh: () => Promise<void>;
  reportError: (title: string, error: unknown) => void;
  clearMeasurement?: () => void;
  api?: SectionPreviewApi;
}

interface SectionStateInput {
  hasNothingToRun: boolean;
  nothingToRunReason: string;
  sectionRunning: boolean;
  snapshot: AppSnapshot;
  sectionRun: SectionRun | null;
  sectionFailure: string;
  sectionOpenClip: SectionClip | null;
  sectionKeyNow: string;
  canPrepare: boolean;
  downloads: PendingDownloads;
  sectionRangeNow: SectionRange | undefined;
  selectedMedia: MediaItem | undefined;
  startSeconds: number | null;
}

export function createSectionPreview(deps: SectionPreviewDeps) {
  let shownState = false;
  let rangesState: Record<string, SectionRange> = {};
  let runState: SectionRun | null = null;
  let clipState: SectionClip | null = null;

  const getShown = deps.getShown ?? (() => shownState);
  const setShown = deps.setShown ?? ((next: boolean) => (shownState = next));
  const getRanges = deps.getRanges ?? (() => rangesState);
  const setRanges =
    deps.setRanges ?? ((next: Record<string, SectionRange>) => (rangesState = next));
  const getRun = deps.getRun ?? (() => runState);
  const setRun = deps.setRun ?? ((next: SectionRun | null) => (runState = next));
  const getClip = deps.getClip ?? (() => clipState);
  const setClip = deps.setClip ?? ((next: SectionClip | null) => (clipState = next));
  const clearMeasurement = deps.clearMeasurement ?? (() => measurementAnnouncement.set(''));

  const startJobs = (input: StartBatchInput): Promise<unknown> =>
    deps.api ? deps.api.startJobs(input) : api.startJobs(input);
  const cancelJobsForMedia = (mediaId: string): Promise<unknown> =>
    deps.api ? deps.api.cancelJobsForMedia(mediaId) : api.cancelJobsForMedia(mediaId);

  function setRange(mediaId: string, range: SectionRange): void {
    setRanges({ ...getRanges(), [mediaId]: range });
  }

  function isOffered(selectedMedia: MediaItem | undefined, settings: UiSettings): boolean {
    return (
      settings.task === 'video' &&
      selectedMedia?.kind === 'video' &&
      selectedMedia.probe_status === 'ready' &&
      (selectedMedia.frame_count ?? 0) > 0 &&
      sequenceFps(selectedMedia) > 0
    );
  }

  function jobFor(run: SectionRun | null, snapshot: AppSnapshot): JobRecord | undefined {
    return run?.jobId ? snapshot.jobs.find((job) => job.id === run.jobId) : undefined;
  }

  function clipRowFor(
    run: SectionRun | null,
    job: JobRecord | undefined,
    sectionClips: Record<string, ResultSummary[]>,
  ): ResultSummary | undefined {
    return run && job?.status === 'completed'
      ? (sectionClips[run.mediaId] ?? []).find((row) => row.job_id === run.jobId && row.available)
      : undefined;
  }

  function awaitsClip(
    run: SectionRun | null,
    job: JobRecord | undefined,
    clipRow: ResultSummary | undefined,
    bulkLoadedKey: string,
    desiredBulkKey: string,
  ): boolean {
    return Boolean(
      run && job?.status === 'completed' && !clipRow && bulkLoadedKey !== desiredBulkKey,
    );
  }

  function isRunning(
    run: SectionRun | null,
    job: JobRecord | undefined,
    clipRow: ResultSummary | undefined,
    awaits: boolean,
  ): boolean {
    return Boolean(
      run &&
      !run.stopped &&
      !run.failure &&
      !clipRow &&
      (awaits || !job || ['queued', 'starting', 'running', 'cancelling'].includes(job.status)),
    );
  }

  function runningNow(): boolean {
    if (deps.getSectionRunning) return deps.getSectionRunning();
    const run = getRun();
    const job = jobFor(run, deps.getSnapshot());
    const clipRow = clipRowFor(run, job, deps.getSectionClips?.() ?? {});
    const bulk = deps.getBulkKeys?.() ?? { loaded: '', desired: '' };
    const awaits = awaitsClip(run, job, clipRow, bulk.loaded, bulk.desired);
    return isRunning(run, job, clipRow, awaits);
  }

  function isOtherJobBusy(
    run: SectionRun | null,
    snapshot: AppSnapshot,
    startingJob: boolean,
  ): boolean {
    const own = (job: { id: string; media_id: string }): boolean =>
      Boolean(run && run.mediaId === job.media_id && (!run.jobId || run.jobId === job.id));
    const active = snapshot.runtime.active_job_id;
    const activeJob = active ? snapshot.jobs.find((job) => job.id === active) : undefined;
    // The host reports the running job before the list of jobs has its row: while the preview is
    // still being started, that job is its own.
    const startingOwn = Boolean(run && !run.jobId);
    return Boolean(
      (active && !(activeJob ? own(activeJob) : startingOwn)) ||
      snapshot.jobs.some(
        (job) => (job.status === 'queued' || job.status === 'starting') && !own(job),
      ) ||
      (startingJob && !run),
    );
  }

  function resolveJobId(run: SectionRun, snapshot: AppSnapshot): SectionRun | null {
    const own = snapshot.jobs.find(
      (job) => job.media_id === run.mediaId && !run.before.includes(job.id),
    );
    return own ? { ...run, jobId: own.id } : null;
  }

  function clipFromRow(
    run: SectionRun,
    clipRow: ResultSummary,
    selectedMedia: MediaItem | undefined,
  ): SectionClip {
    const fps = selectedMedia ? sequenceFps(selectedMedia) : 1;
    return {
      mediaId: run.mediaId,
      jobId: clipRow.job_id,
      key: run.key,
      offset: run.frames.start_frame / Math.max(1, fps),
    };
  }

  function failureFor(run: SectionRun | null, job: JobRecord | undefined): string {
    return run?.stopped
      ? ''
      : run?.failure ||
          (job && ['failed', 'interrupted'].includes(job.status)
            ? job.error || translate('sectionPreview.didNotFinish')
            : '');
  }

  function keyNow(
    on: boolean,
    clip: SectionClip | null,
    selectedMedia: MediaItem | undefined,
    ranges: Record<string, SectionRange>,
    settings: UiSettings,
  ): string {
    return on &&
      clip &&
      selectedMedia?.id === clip.mediaId &&
      settings.task &&
      ranges[selectedMedia.id]
      ? deps.sectionKeyFor(selectedMedia, ranges[selectedMedia.id], settings)
      : '';
  }

  function openClipFor(
    clip: SectionClip | null,
    selectedMedia: MediaItem | undefined,
  ): SectionClip | null {
    return clip && selectedMedia?.id === clip.mediaId ? clip : null;
  }

  function rangeFor(
    ranges: Record<string, SectionRange>,
    selectedMedia: MediaItem | undefined,
  ): SectionRange | undefined {
    return selectedMedia ? ranges[selectedMedia.id] : undefined;
  }

  function stateFor(input: SectionStateInput): SectionPhase {
    return sectionPhase({
      emptyReason: input.hasNothingToRun ? input.nothingToRunReason : '',
      running: input.sectionRunning,
      frame:
        input.snapshot.runtime.active_job_id === input.sectionRun?.jobId
          ? (input.snapshot.runtime.frames_processed ?? 0)
          : 0,
      frames:
        (input.snapshot.runtime.active_job_id === input.sectionRun?.jobId
          ? input.snapshot.runtime.total_frames
          : 0) ||
        (input.sectionRun
          ? input.sectionRun.frames.end_frame - input.sectionRun.frames.start_frame
          : 0),
      secondsLeft:
        input.snapshot.runtime.active_job_id === input.sectionRun?.jobId
          ? input.snapshot.runtime.estimated_remaining_seconds
          : null,
      failure: input.sectionFailure,
      clip: Boolean(input.sectionOpenClip),
      stale: Boolean(
        input.sectionOpenClip &&
        input.sectionKeyNow &&
        input.sectionKeyNow !== input.sectionOpenClip.key,
      ),
      download:
        input.canPrepare && input.downloads.bytes > 0 ? formatBytes(input.downloads.bytes) : '',
      downloadNeeded: input.canPrepare && input.downloads.stages.length > 0,
      estimate:
        input.sectionRangeNow && input.selectedMedia
          ? sectionEstimate(
              input.startSeconds,
              input.sectionRangeNow,
              input.selectedMedia.duration_seconds,
            )
          : null,
    });
  }

  async function start(): Promise<void> {
    const media = deps.getSelectedMedia();
    const currentSettings = deps.getSettings();
    if (
      !media ||
      media.kind !== 'video' ||
      !currentSettings.task ||
      deps.getStartingJob() ||
      runningNow() ||
      deps.getPreparing()
    )
      return;
    const range = getRanges()[media.id];
    const frames = range ? sequenceFrameRange(range, media) : null;
    if (!range || !frames) return;
    const task = currentSettings.task;
    // Models that are not downloaded yet come first, as they do for Start.
    if (deps.getCanPrepare()) {
      const targets = deps.getDownloads().stages.flatMap((stage) => stageTargets(stage));
      if (!(await deps.downloadModels(targets, translate('startReasons.verbPreview')))) return;
      await deps.waitForPlan();
      // Another file, task or job meanwhile: the click is not for this any more.
      if (
        !getShown() ||
        deps.getSelectedMedia()?.id !== media.id ||
        deps.getSettings().task !== task
      )
        return;
    }
    const before = new Set(deps.getSnapshot().jobs.map((job) => job.id));
    setRun({
      mediaId: media.id,
      jobId: '',
      frames,
      key: deps.sectionKeyFor(media, range, deps.getSettings()),
      failure: '',
      before: [...before],
    });
    deps.setStartingJob(true);
    try {
      clearMeasurement();
      const input = deps.makeStartInput([media.id], task, false, frames);
      await startJobs(input);
      deps.keepBenchmarkModelsUsed([
        input.model_id,
        input.video_model_id,
        ...input.fix_stages.map((stage) => stage.model_id),
        ...(input.step_stages ?? []).map((stage) => stage.model_id),
      ]);
      await deps.refresh();
      const job = deps
        .getSnapshot()
        .jobs.find((entry) => entry.media_id === media.id && !before.has(entry.id));
      const currentRun = getRun();
      if (currentRun && job) setRun({ ...currentRun, jobId: job.id });
    } catch (error) {
      // Plain error text without raw code prefixes.
      const currentRun = getRun();
      if (currentRun) setRun({ ...currentRun, failure: plainError(error).message });
    } finally {
      deps.setStartingJob(false);
    }
  }

  async function stop(): Promise<void> {
    const currentRun = getRun();
    const media = currentRun?.mediaId;
    // The job winds down; until it has, it is still the preview's own.
    if (currentRun) setRun({ ...currentRun, stopped: true });
    if (!media) return;
    try {
      await cancelJobsForMedia(media);
    } catch (error) {
      deps.reportError(translate('sectionPreview.stopFailed'), error);
    }
  }

  // The preview ends: a run that still goes on stops with it, a clip is forgotten.
  function end(): void {
    if (!getRun() && !getClip()) return;
    if (runningNow()) void stop();
    setRun(null);
    setClip(null);
  }

  return {
    getShown,
    setShown,
    getRanges,
    setRange,
    getRun,
    setRun,
    getClip,
    setClip,
    isOffered,
    jobFor,
    clipRowFor,
    awaitsClip,
    isRunning,
    isOtherJobBusy,
    resolveJobId,
    clipFromRow,
    failureFor,
    keyNow,
    openClipFor,
    rangeFor,
    stateFor,
    start,
    stop,
    end,
  };
}
