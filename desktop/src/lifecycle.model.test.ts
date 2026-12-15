import fc from 'fast-check';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from './lib/api';
import { demoSnapshot } from './lib/demo';
import { createPlanClient, type PlanState } from './lib/jobPlanClient';
import { patchRequestKey } from './lib/previewPatch';
import { PreviewSquare, type PatchSlot, type PatchWanted } from './lib/previewSquare';
import { createStartEstimate } from './lib/startEstimate';
import { buildStartInput } from './lib/startInput';
import type { AppSnapshot, PatchRegion, PatchState, WorkerEnvelope } from './lib/types';
import {
  applyWorkerEnvelope,
  resultPreviewForSelectedMedia,
  withFinishedTiles,
} from './lib/workerEvents';

vi.mock('./lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('./lib/api')>();
  return {
    ...actual,
    isTauri: () => true,
    requestPatchPreview: vi.fn(),
    cancelPatchPreview: vi.fn(),
  };
});

const requestPatchPreview = vi.mocked(api.requestPatchPreview);
const cancelPatchPreview = vi.mocked(api.cancelPatchPreview);

/** Fixed deterministic seed for PR runs; override with FC_SEED for nightly random exploration. */
const PR_SEED = Number(process.env.FC_SEED ?? 20261215);

type TerminalOutcome = 'completed' | 'failed' | 'cancelled' | 'disconnected';

interface TrackedJob {
  id: string;
  generation: number;
  isVideo: boolean;
  status: 'active' | TerminalOutcome;
  terminalCount: number;
  outputPath: string;
}

interface JobLifecycleModel {
  generation: number;
  nextJobSeq: number;
  workerState: 'idle' | 'negotiating' | 'ready' | 'failed';
  activeJobId: string;
  batchIds: string[];
  jobs: Map<string, TrackedJob>;
  delayed: Array<{ envelope: WorkerEnvelope; generation: number }>;
  delivered: Array<{ envelope: WorkerEnvelope; generation: number }>;
  unknownAccepted: number;
}

interface JobLifecycleReal {
  snapshot: AppSnapshot;
  /** Window-side correlation gate wrapping applyWorkerEnvelope (mirrors App.svelte). */
  knownActiveIds: Set<string>;
  currentGeneration: number;
  acceptedEnvelopes: WorkerEnvelope[];
  droppedEnvelopes: Array<{ envelope: WorkerEnvelope; reason: string }>;
}

const TERMINAL_TYPES = new Set([
  'job_completed',
  'video_job_completed',
  'job_failed',
  'job_cancelled',
]);

const JOB_SCOPED_TYPES = new Set([
  'progress',
  'stage_started',
  'stage_completed',
  'video_tile_progress',
  'video_stage_progress',
  'video_frame_started',
  'video_frame_completed',
  'live_preview_frame',
  'engine_status',
  'job_completed',
  'video_job_completed',
  'job_failed',
  'job_cancelled',
]);

function makeJobSnapshot(): AppSnapshot {
  const snapshot = demoSnapshot();
  snapshot.media = [
    {
      id: 'media-1',
      name: 'sample.png',
      path: '/synthetic/sample.png',
      kind: 'image',
      width: 256,
      height: 256,
      frame_count: 1,
      fps: 0,
      duration_seconds: 0,
      preview_data_url: 'data:image/jpeg;base64,source',
      probe_status: 'ready',
      error: '',
      selected: true,
    },
  ];
  snapshot.jobs = [];
  snapshot.runtime.worker = 'ready';
  snapshot.runtime.active_job_id = '';
  snapshot.runtime.active_batch_job_ids = [];
  snapshot.runtime.result_preview_data_url = '';
  snapshot.runtime.last_output_path = '';
  return snapshot;
}

function dispatchCorrelatedEnvelope(
  real: JobLifecycleReal,
  envelope: WorkerEnvelope,
  envelopeGeneration: number,
): boolean {
  const jobId = String(envelope.data.job_id ?? '');

  if (
    envelopeGeneration !== real.currentGeneration &&
    envelope.type !== 'worker_ready' &&
    envelope.type !== 'engine_info'
  ) {
    real.droppedEnvelopes.push({ envelope, reason: 'stale_generation' });
    return false;
  }

  if (JOB_SCOPED_TYPES.has(envelope.type)) {
    // Unknown or already-terminated job ids must never mutate window state.
    if (!jobId || !real.knownActiveIds.has(jobId)) {
      if (real.snapshot.runtime.active_job_id) {
        // Also prove applyWorkerEnvelope itself rejects foreign job ids while a job is active.
        const unchanged = applyWorkerEnvelope(real.snapshot, envelope);
        expect(unchanged).toBe(real.snapshot);
      }
      real.droppedEnvelopes.push({ envelope, reason: 'unknown_or_terminated_id' });
      return false;
    }
  }

  if (envelope.type === 'job_started' && jobId) {
    real.knownActiveIds.add(jobId);
  }

  const next =
    envelope.type === 'tile_update'
      ? withFinishedTiles(real.snapshot, envelope)
      : applyWorkerEnvelope(real.snapshot, envelope);
  real.snapshot = next;
  real.acceptedEnvelopes.push(envelope);

  if (TERMINAL_TYPES.has(envelope.type) && jobId) {
    real.knownActiveIds.delete(jobId);
  }
  return true;
}

function assertJobInvariants(model: JobLifecycleModel, real: JobLifecycleReal): void {
  expect(model.unknownAccepted).toBe(0);
  expect(Number.isFinite(real.snapshot.runtime.progress)).toBe(true);
  expect(real.snapshot.runtime.progress).toBeGreaterThanOrEqual(0);
  expect(real.snapshot.runtime.progress).toBeLessThanOrEqual(100);
  expect(real.snapshot.runtime.active_job_id).toBe(model.activeJobId);
  expect(real.snapshot.runtime.active_batch_job_ids ?? []).toEqual(model.batchIds);
  expect(real.snapshot.runtime.worker).toBe(model.workerState);

  // While any job is active, a live preview frame must never leak into the comparison preview.
  if (real.snapshot.runtime.active_job_id) {
    expect(resultPreviewForSelectedMedia(real.snapshot)).toBe('');
  }

  // M1: no job can ever record more than one terminal outcome.
  for (const job of model.jobs.values()) {
    expect(job.terminalCount).toBeLessThanOrEqual(1);
    if (job.status === 'active') {
      expect(job.terminalCount).toBe(0);
      expect(real.knownActiveIds.has(job.id)).toBe(true);
    } else {
      expect(job.terminalCount).toBe(1);
      expect(real.knownActiveIds.has(job.id)).toBe(false);
    }
  }
}

class StartSingleJobCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  constructor(readonly isVideo: boolean) {}

  check(model: Readonly<JobLifecycleModel>): boolean {
    return model.workerState === 'ready' && !model.activeJobId && model.batchIds.length === 0;
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const id = `job-${++model.nextJobSeq}`;
    model.activeJobId = id;
    model.jobs.set(id, {
      id,
      generation: model.generation,
      isVideo: this.isVideo,
      status: 'active',
      terminalCount: 0,
      outputPath: '',
    });
    const envelope: WorkerEnvelope = {
      type: 'job_started',
      data: {
        job_id: id,
        can_keep_partial: true,
        job_steps: [{ kind: 'upscale', model_id: 'span_photo_x4', state: 'waiting' }],
      },
    };
    const accepted = dispatchCorrelatedEnvelope(real, envelope, model.generation);
    expect(accepted).toBe(true);
    model.delivered.push({ envelope, generation: model.generation });
    assertJobInvariants(model, real);
  }

  toString(): string {
    return `StartSingleJob(${this.isVideo ? 'video' : 'photo'})`;
  }
}

class StartPhotoBatchCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  constructor(readonly count: number) {}

  check(model: Readonly<JobLifecycleModel>): boolean {
    return model.workerState === 'ready' && !model.activeJobId && model.batchIds.length === 0;
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const ids: string[] = [];
    for (let i = 0; i < this.count; i++) {
      const id = `batch-${++model.nextJobSeq}`;
      ids.push(id);
      model.jobs.set(id, {
        id,
        generation: model.generation,
        isVideo: false,
        status: 'active',
        terminalCount: 0,
        outputPath: '',
      });
      real.knownActiveIds.add(id);
    }
    model.batchIds = [...ids];
    model.activeJobId = ids[0];
    real.snapshot = {
      ...real.snapshot,
      runtime: {
        ...real.snapshot.runtime,
        active_batch_job_ids: [...ids],
      },
    };
    const envelope: WorkerEnvelope = {
      type: 'job_started',
      data: { job_id: ids[0], can_keep_partial: true },
    };
    dispatchCorrelatedEnvelope(real, envelope, model.generation);
    model.delivered.push({ envelope, generation: model.generation });
    assertJobInvariants(model, real);
  }

  toString(): string {
    return `StartPhotoBatch(${this.count})`;
  }
}

class EmitProgressCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  constructor(
    readonly percentage: number,
    readonly completedTiles: number,
    readonly targetIndex: number,
    readonly kind: 'progress' | 'stage_started' | 'video_frame' | 'live_preview',
  ) {}

  check(model: Readonly<JobLifecycleModel>): boolean {
    return Boolean(model.activeJobId);
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const candidates = model.batchIds.length ? model.batchIds : [model.activeJobId];
    const targetId = candidates[this.targetIndex % candidates.length];
    const job = model.jobs.get(targetId);
    if (!job || job.status !== 'active') return;

    let envelope: WorkerEnvelope;
    if (this.kind === 'stage_started') {
      envelope = {
        type: 'stage_started',
        data: {
          job_id: targetId,
          stage_index: 0,
          stage_count: 1,
          stage_kind: 'upscale',
          primary: true,
        },
      };
    } else if (this.kind === 'video_frame') {
      envelope = {
        type: 'video_frame_completed',
        data: {
          job_id: targetId,
          frames_processed: Math.max(1, this.completedTiles),
          total_frames: 20,
          elapsed_seconds: 2,
          estimated_remaining_seconds: 4,
          jpeg_base64: 'frame-preview',
        },
      };
    } else if (this.kind === 'live_preview') {
      envelope = {
        type: 'live_preview_frame',
        data: {
          job_id: targetId,
          preview_kind: 'video',
          jpeg_base64: 'live-preview',
        },
      };
    } else {
      envelope = {
        type: 'progress',
        data: {
          job_id: targetId,
          percentage: this.percentage,
          completed_tiles: this.completedTiles,
          total_tiles: 16,
          elapsed_seconds: 1.5,
          estimated_remaining_seconds: 3.0,
        },
      };
    }

    const beforeActiveProgress = real.snapshot.runtime.progress;
    const isOffScreenBatchMember =
      model.batchIds.includes(targetId) && targetId !== model.activeJobId;
    dispatchCorrelatedEnvelope(real, envelope, model.generation);
    model.delivered.push({ envelope, generation: model.generation });

    if (isOffScreenBatchMember) {
      expect(real.snapshot.runtime.progress).toBe(beforeActiveProgress);
    }
    assertJobInvariants(model, real);
  }

  toString(): string {
    return `EmitProgress(${this.kind}, ${this.percentage}%)`;
  }
}

class EmitUnknownIdCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  constructor(
    readonly unknownId: string,
    readonly eventType:
      | 'progress'
      | 'job_completed'
      | 'video_job_completed'
      | 'job_failed'
      | 'job_cancelled'
      | 'engine_status',
  ) {}

  check(): boolean {
    return true;
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const before = real.snapshot;
    const envelope: WorkerEnvelope = {
      type: this.eventType,
      data: {
        job_id: this.unknownId,
        percentage: 77,
        output_path: '/synthetic/bogus.png',
        error_message: 'bogus',
        message: 'bogus',
      },
    };
    const accepted = dispatchCorrelatedEnvelope(real, envelope, model.generation);
    if (accepted) model.unknownAccepted += 1;
    expect(accepted).toBe(false);
    expect(real.snapshot).toBe(before);
    assertJobInvariants(model, real);
  }

  toString(): string {
    return `EmitUnknownId(${this.unknownId}, ${this.eventType})`;
  }
}

class FinishJobCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  constructor(
    readonly outcome: 'completed' | 'failed' | 'cancelled',
    readonly targetIndex: number,
    readonly partial: boolean,
  ) {}

  check(model: Readonly<JobLifecycleModel>): boolean {
    return Boolean(model.activeJobId) || model.batchIds.length > 0;
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const candidates = model.batchIds.length ? model.batchIds : [model.activeJobId];
    const targetId = candidates[this.targetIndex % candidates.length];
    const job = model.jobs.get(targetId);
    if (!job || job.status !== 'active') return;

    const envelopeType =
      this.outcome === 'completed'
        ? job.isVideo && !model.batchIds.length
          ? 'video_job_completed'
          : 'job_completed'
        : this.outcome === 'failed'
          ? 'job_failed'
          : 'job_cancelled';

    const outputPath = this.outcome === 'completed' ? `/synthetic/out-${targetId}.png` : '';
    const envelope: WorkerEnvelope = {
      type: envelopeType,
      data: {
        job_id: targetId,
        output_path: outputPath,
        partial: this.outcome === 'completed' && this.partial,
        finished_tiles: 4,
        total_tiles: 16,
        error_message: this.outcome === 'failed' ? 'synthetic failure' : '',
      },
    };

    const accepted = dispatchCorrelatedEnvelope(real, envelope, model.generation);
    expect(accepted).toBe(true);
    model.delivered.push({ envelope, generation: model.generation });

    job.status = this.outcome;
    job.terminalCount += 1;
    job.outputPath = outputPath;

    if (model.batchIds.includes(targetId)) {
      model.batchIds = model.batchIds.filter((entry) => entry !== targetId);
      if (model.activeJobId === targetId) {
        model.activeJobId = model.batchIds[0] ?? '';
      }
    } else if (model.activeJobId === targetId) {
      model.activeJobId = '';
    }

    if (!model.activeJobId) {
      expect(real.snapshot.runtime.tiles_completed).toBe(0);
      expect(real.snapshot.runtime.job_steps).toEqual([]);
    }
    assertJobInvariants(model, real);
  }

  toString(): string {
    return `FinishJob(${this.outcome}, partial=${this.partial})`;
  }
}

class BufferStaleEnvelopeCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  constructor(readonly kind: 'progress' | 'job_completed' | 'job_failed') {}

  check(model: Readonly<JobLifecycleModel>): boolean {
    return Boolean(model.activeJobId);
  }

  run(model: JobLifecycleModel): void {
    const envelope: WorkerEnvelope = {
      type: this.kind,
      data: {
        job_id: model.activeJobId,
        percentage: 42,
        completed_tiles: 5,
        total_tiles: 16,
        output_path: `/synthetic/delayed-${model.activeJobId}.png`,
        error_message: 'delayed error',
      },
    };
    model.delayed.push({ envelope, generation: model.generation });
  }

  toString(): string {
    return `BufferStaleEnvelope(${this.kind})`;
  }
}

class DeliverReorderedOrDuplicateCommand implements fc.Command<
  JobLifecycleModel,
  JobLifecycleReal
> {
  constructor(
    readonly pick: number,
    readonly fromDelayed: boolean,
  ) {}

  check(model: Readonly<JobLifecycleModel>): boolean {
    return this.fromDelayed ? model.delayed.length > 0 : model.delivered.length > 0;
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const source = this.fromDelayed ? model.delayed : model.delivered;
    const index = this.pick % source.length;
    const item = this.fromDelayed ? source.splice(index, 1)[0] : source[index];
    const jobId = String(item.envelope.data.job_id ?? '');
    const job = jobId ? model.jobs.get(jobId) : undefined;
    const shouldDrop =
      item.generation !== model.generation ||
      !job ||
      job.status !== 'active' ||
      item.envelope.type === 'job_started';

    // Do not re-deliver job_started for an already-known job id as a new start.
    if (item.envelope.type === 'job_started') {
      assertJobInvariants(model, real);
      return;
    }

    const before = real.snapshot;
    const accepted = dispatchCorrelatedEnvelope(real, item.envelope, item.generation);

    if (shouldDrop) {
      expect(accepted).toBe(false);
      expect(real.snapshot).toBe(before);
    } else if (TERMINAL_TYPES.has(item.envelope.type) && job) {
      expect(accepted).toBe(true);
      job.status =
        item.envelope.type === 'job_failed'
          ? 'failed'
          : item.envelope.type === 'job_cancelled'
            ? 'cancelled'
            : 'completed';
      job.terminalCount += 1;
      if (model.batchIds.includes(job.id)) {
        model.batchIds = model.batchIds.filter((entry) => entry !== job.id);
        if (model.activeJobId === job.id) {
          model.activeJobId = model.batchIds[0] ?? '';
        }
      } else if (model.activeJobId === job.id) {
        model.activeJobId = '';
      }
    }

    assertJobInvariants(model, real);
  }

  toString(): string {
    return `Deliver(${this.fromDelayed ? 'reordered' : 'duplicate'})`;
  }
}

class EngineRestartCommand implements fc.Command<JobLifecycleModel, JobLifecycleReal> {
  check(): boolean {
    return true;
  }

  run(model: JobLifecycleModel, real: JobLifecycleReal): void {
    const deadGeneration = model.generation;
    const interruptedIds = [...(model.activeJobId ? [model.activeJobId] : []), ...model.batchIds];
    for (const id of new Set(interruptedIds)) {
      const job = model.jobs.get(id);
      if (job && job.status === 'active') {
        job.status = 'disconnected';
        job.terminalCount += 1;
      }
      real.knownActiveIds.delete(id);
    }

    model.generation += 1;
    real.currentGeneration = model.generation;
    model.activeJobId = '';
    model.batchIds = [];
    real.snapshot = {
      ...real.snapshot,
      runtime: {
        ...real.snapshot.runtime,
        active_job_id: '',
        active_batch_job_ids: [],
        tiles_completed: 0,
        tiles_total: 0,
        job_steps: [],
      },
    };

    // Host restarts worker: worker_ready -> engine_info.
    model.workerState = 'negotiating';
    dispatchCorrelatedEnvelope(real, { type: 'worker_ready', data: {} }, model.generation);
    assertJobInvariants(model, real);

    model.workerState = 'ready';
    dispatchCorrelatedEnvelope(
      real,
      {
        type: 'engine_info',
        data: {
          protocol_version: 1,
          minimum_protocol_version: 1,
          engine_id: `engine-gen-${model.generation}`,
          engine_version: '0.8.0-test',
          features: ['patch_preview'],
          model_formats: ['safetensors'],
          video_engines: [],
        },
      },
      model.generation,
    );

    // Stale message from the dead generation must be rejected immediately.
    if (interruptedIds.length > 0) {
      const before = real.snapshot;
      const accepted = dispatchCorrelatedEnvelope(
        real,
        {
          type: 'job_completed',
          data: { job_id: interruptedIds[0], output_path: '/synthetic/dead-gen.png' },
        },
        deadGeneration,
      );
      expect(accepted).toBe(false);
      expect(real.snapshot).toBe(before);
    }

    assertJobInvariants(model, real);
  }

  toString(): string {
    return 'EngineRestart';
  }
}

// ---------------------------------------------------------------------------
// Model 2: PreviewSquare request correlation (M1) + preview funnel (M11)
// ---------------------------------------------------------------------------

type FunnelDropReason = 'superseded' | 'held' | 'cancelled' | 'error';

interface DeferredPatchCall {
  callId: number;
  slot: PatchSlot;
  key: string;
  sentGen: number;
  resolve: () => void;
  reject: (error: Error) => void;
  settled: boolean;
}

interface PreviewFunnelCounts {
  requested: number;
  shown: number;
  dropped: Record<FunnelDropReason, number>;
}

interface PreviewModel {
  installed: string;
  wantedKey: Record<PatchSlot, string>;
  sentGen: Record<PatchSlot, number>;
  /** Generation of the latest slot request that is currently eligible to show. */
  latestEligibleCallId: Record<PatchSlot, number | null>;
  latestRequestErrored: Record<PatchSlot, boolean>;
  funnel: Record<PatchSlot, PreviewFunnelCounts>;
  inFlight: DeferredPatchCall[];
  nextCallId: number;
  lastRegionX: Record<PatchSlot, number>;
  lastModel: Record<PatchSlot, string>;
  /** Tracks whether a slot was held while in-flight and expects a resend on next sync. */
  expectRedo: Record<PatchSlot, boolean>;
}

interface PreviewReal {
  square: PreviewSquare;
  pending: Record<PatchSlot, boolean>;
  errors: Record<PatchSlot, string>;
  patchStates: Record<PatchSlot, PatchState | undefined>;
  isOpen: boolean;
}

function emptyFunnel(): PreviewFunnelCounts {
  return {
    requested: 0,
    shown: 0,
    dropped: { superseded: 0, held: 0, cancelled: 0, error: 0 },
  };
}

function totalDropped(counts: PreviewFunnelCounts): number {
  return (
    counts.dropped.superseded +
    counts.dropped.held +
    counts.dropped.cancelled +
    counts.dropped.error
  );
}

function makePatchWanted(
  slot: PatchSlot,
  x: number,
  modelId: string,
  stageLimit?: number,
): PatchWanted {
  const region: PatchRegion = { x, y: 0, width: 384, height: 384 };
  const input = buildStartInput(demoSnapshot().settings, {
    mediaIds: ['photo-1'],
    task: 'upscale',
    batchMode: false,
  });
  return {
    mediaId: 'photo-1',
    slot,
    region,
    input: { ...input, model_id: modelId },
    stageLimit,
  };
}

function assertPreviewInvariants(model: PreviewModel, real: PreviewReal, settled = false): void {
  for (const slot of ['a', 'b'] as const) {
    // M1: a cancelled slot must never show a stale answered key, error, or pending flag.
    if (model.wantedKey[slot] === '') {
      expect(real.square.patchWantedKey[slot]).toBe('');
      expect(real.square.patchAnsweredKey[slot]).toBe('');
      expect(real.pending[slot]).toBe(false);
      expect(real.errors[slot]).toBe('');
    }

    const inFlightForSlot = model.inFlight.filter((call) => !call.settled && call.slot === slot);
    const accounted = model.funnel[slot].shown + totalDropped(model.funnel[slot]);
    // M11 intermediate balance: requested === shown + dropped + in_flight
    expect(model.funnel[slot].requested - accounted - inFlightForSlot.length).toBe(0);

    if (settled) {
      // M11 settled funnel balance: requested - shown - dropped(reason) === 0
      expect(inFlightForSlot.length).toBe(0);
      expect(
        model.funnel[slot].requested - model.funnel[slot].shown - totalDropped(model.funnel[slot]),
      ).toBe(0);

      // Liveness: if slot is open with a wanted key and latest request did not error,
      // the newest wanted key must be answered and pending must clear.
      if (
        model.wantedKey[slot] !== '' &&
        !model.latestRequestErrored[slot] &&
        !model.expectRedo[slot]
      ) {
        expect(real.square.patchAnsweredKey[slot]).toBe(model.wantedKey[slot]);
        expect(real.pending[slot]).toBe(false);
        expect(real.errors[slot]).toBe('');
      }
    }
  }
}

class SyncPatchCommand implements fc.AsyncCommand<PreviewModel, PreviewReal> {
  constructor(
    readonly slot: PatchSlot,
    readonly x: number,
    readonly modelId: string,
    readonly renewed: boolean,
  ) {}

  check(): boolean {
    return true;
  }

  async run(model: PreviewModel, real: PreviewReal): Promise<void> {
    const req = makePatchWanted(this.slot, this.x, this.modelId);
    const key = patchRequestKey(req);
    model.wantedKey[this.slot] = key;
    model.lastRegionX[this.slot] = this.x;
    model.lastModel[this.slot] = this.modelId;
    model.expectRedo[this.slot] = false;
    real.square.syncPatch(this.slot, req, model.installed, this.renewed, false);
    assertPreviewInvariants(model, real);
  }

  toString(): string {
    return `SyncPatch(${this.slot}, x=${this.x}, ${this.modelId}, renewed=${this.renewed})`;
  }
}

class HoldPatchCommand implements fc.AsyncCommand<PreviewModel, PreviewReal> {
  constructor(readonly slot: PatchSlot) {}

  check(model: Readonly<PreviewModel>): boolean {
    return model.wantedKey[this.slot] !== '';
  }

  async run(model: PreviewModel, real: PreviewReal): Promise<void> {
    const hadInFlight = model.inFlight.some((call) => !call.settled && call.slot === this.slot);
    model.sentGen[this.slot] += 1;
    model.latestEligibleCallId[this.slot] = null;
    if (hadInFlight) {
      model.expectRedo[this.slot] = true;
    }
    real.square.holdPatch(this.slot);
    assertPreviewInvariants(model, real);
  }

  toString(): string {
    return `HoldPatch(${this.slot})`;
  }
}

class CancelSlotCommand implements fc.AsyncCommand<PreviewModel, PreviewReal> {
  constructor(readonly slot: PatchSlot) {}

  check(): boolean {
    return true;
  }

  async run(model: PreviewModel, real: PreviewReal): Promise<void> {
    model.wantedKey[this.slot] = '';
    model.sentGen[this.slot] += 1;
    model.latestEligibleCallId[this.slot] = null;
    model.latestRequestErrored[this.slot] = false;
    model.expectRedo[this.slot] = false;
    real.square.syncPatch(this.slot, null, model.installed);
    assertPreviewInvariants(model, real);
  }

  toString(): string {
    return `CancelSlot(${this.slot})`;
  }
}

class UpdatePatchCommand implements fc.AsyncCommand<PreviewModel, PreviewReal> {
  check(model: Readonly<PreviewModel>): boolean {
    return model.wantedKey.a !== '' || model.wantedKey.b !== '';
  }

  async run(model: PreviewModel, real: PreviewReal): Promise<void> {
    real.square.updatePatch();
    assertPreviewInvariants(model, real);
  }

  toString(): string {
    return 'UpdatePatch';
  }
}

class DeliverHostAnswerCommand implements fc.AsyncCommand<PreviewModel, PreviewReal> {
  constructor(
    readonly pick: number,
    readonly fail: boolean,
  ) {}

  check(model: Readonly<PreviewModel>): boolean {
    return model.inFlight.some((call) => !call.settled);
  }

  async run(model: PreviewModel, real: PreviewReal): Promise<void> {
    const pending = model.inFlight.filter((call) => !call.settled);
    if (!pending.length) return;
    const call = pending[this.pick % pending.length];
    await settleDeferredCall(model, real, call, this.fail);
    assertPreviewInvariants(model, real);
  }

  toString(): string {
    return `DeliverHostAnswer(pick=${this.pick}, fail=${this.fail})`;
  }
}

class AdvanceTimersCommand implements fc.AsyncCommand<PreviewModel, PreviewReal> {
  constructor(readonly ms: number) {}

  check(): boolean {
    return true;
  }

  async run(model: PreviewModel, real: PreviewReal): Promise<void> {
    await vi.advanceTimersByTimeAsync(this.ms);
    assertPreviewInvariants(model, real);
  }

  toString(): string {
    return `AdvanceTimers(${this.ms}ms)`;
  }
}

async function settleDeferredCall(
  model: PreviewModel,
  real: PreviewReal,
  call: DeferredPatchCall,
  fail: boolean,
): Promise<void> {
  if (call.settled) return;
  call.settled = true;
  const isLatest = model.latestEligibleCallId[call.slot] === call.callId;
  const slotOpen = model.wantedKey[call.slot] !== '';

  if (fail) {
    call.reject(new Error(`host failure #${call.callId}`));
  } else {
    call.resolve();
  }
  // Flush promise microtasks without advancing fake timers yet.
  await vi.advanceTimersByTimeAsync(0);

  if (!slotOpen) {
    model.funnel[call.slot].dropped.cancelled += 1;
  } else if (!isLatest) {
    const reason: FunnelDropReason = model.expectRedo[call.slot] ? 'held' : 'superseded';
    model.funnel[call.slot].dropped[reason] += 1;
  } else if (fail) {
    model.funnel[call.slot].dropped.error += 1;
    model.latestRequestErrored[call.slot] = true;
    expect(real.errors[call.slot]).toContain(`host failure #${call.callId}`);
  } else {
    model.funnel[call.slot].shown += 1;
    model.latestRequestErrored[call.slot] = false;
    expect(real.square.patchAnsweredKey[call.slot]).toBe(call.key);
  }
}

// ---------------------------------------------------------------------------
// Model 3: Generation-gated plan & estimate clients (M1)
// ---------------------------------------------------------------------------

interface AsyncCall<T> {
  id: number;
  key: string;
  resolve: (value: T) => void;
  reject: (error: Error) => void;
  settled: boolean;
}

describe('T1 lifecycle model-based race tests (M1 + M11)', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.setSystemTime(10_000);
    vi.spyOn(console, 'error').mockImplementation(() => {});
    requestPatchPreview.mockReset();
    cancelPatchPreview.mockReset().mockResolvedValue(undefined);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
  });

  it('preserves M1 job lifecycle invariants under reordering, duplicates, unknown ids, cancel, and engine restart', () => {
    const commandsArb = fc.commands(
      [
        fc.boolean().map((isVideo) => new StartSingleJobCommand(isVideo)),
        fc.integer({ min: 2, max: 3 }).map((count) => new StartPhotoBatchCommand(count)),
        fc
          .tuple(
            fc.integer({ min: 0, max: 100 }),
            fc.integer({ min: 0, max: 16 }),
            fc.nat({ max: 5 }),
            fc.constantFrom<'progress' | 'stage_started' | 'video_frame' | 'live_preview'>(
              'progress',
              'stage_started',
              'video_frame',
              'live_preview',
            ),
          )
          .map(([pct, tiles, idx, kind]) => new EmitProgressCommand(pct, tiles, idx, kind)),
        fc
          .tuple(
            fc.constantFrom('unknown-1', 'ghost-99', 'stale-other'),
            fc.constantFrom<
              | 'progress'
              | 'job_completed'
              | 'video_job_completed'
              | 'job_failed'
              | 'job_cancelled'
              | 'engine_status'
            >(
              'progress',
              'job_completed',
              'video_job_completed',
              'job_failed',
              'job_cancelled',
              'engine_status',
            ),
          )
          .map(([id, type]) => new EmitUnknownIdCommand(id, type)),
        fc
          .tuple(
            fc.constantFrom<'completed' | 'failed' | 'cancelled'>(
              'completed',
              'failed',
              'cancelled',
            ),
            fc.nat({ max: 5 }),
            fc.boolean(),
          )
          .map(([outcome, idx, partial]) => new FinishJobCommand(outcome, idx, partial)),
        fc
          .constantFrom<'progress' | 'job_completed' | 'job_failed'>(
            'progress',
            'job_completed',
            'job_failed',
          )
          .map((kind) => new BufferStaleEnvelopeCommand(kind)),
        fc
          .tuple(fc.nat({ max: 10 }), fc.boolean())
          .map(([pick, delayed]) => new DeliverReorderedOrDuplicateCommand(pick, delayed)),
        fc.constant(new EngineRestartCommand()),
      ],
      { maxCommands: 45 },
    );

    fc.assert(
      fc.property(commandsArb, (cmds) => {
        const model: JobLifecycleModel = {
          generation: 1,
          nextJobSeq: 0,
          workerState: 'ready',
          activeJobId: '',
          batchIds: [],
          jobs: new Map(),
          delayed: [],
          delivered: [],
          unknownAccepted: 0,
        };
        const real: JobLifecycleReal = {
          snapshot: makeJobSnapshot(),
          knownActiveIds: new Set(),
          currentGeneration: 1,
          acceptedEnvelopes: [],
          droppedEnvelopes: [],
        };

        fc.modelRun(() => ({ model, real }), cmds);

        // Drain any remaining active jobs via cancel so we assert final M1 exact-terminal outcome.
        const remaining = [...model.jobs.values()].filter((job) => job.status === 'active');
        for (const job of remaining) {
          const accepted = dispatchCorrelatedEnvelope(
            real,
            { type: 'job_cancelled', data: { job_id: job.id } },
            model.generation,
          );
          expect(accepted).toBe(true);
          job.status = 'cancelled';
          job.terminalCount += 1;
          model.batchIds = model.batchIds.filter((id) => id !== job.id);
          if (model.activeJobId === job.id) {
            model.activeJobId = model.batchIds[0] ?? '';
          }
        }

        // M1 final check: every started job reached exact terminal count === 1.
        for (const job of model.jobs.values()) {
          expect(job.terminalCount).toBe(1);
          expect(job.status).not.toBe('active');
        }
        assertJobInvariants(model, real);
      }),
      { seed: PR_SEED, numRuns: 75 },
    );
  });

  it('preserves M1 request correlation and M11 preview funnel balance in PreviewSquare under out-of-order answers, holds, and mid-flight cancel', async () => {
    const commandsArb = fc.commands(
      [
        fc
          .tuple(
            fc.constantFrom<PatchSlot>('a', 'b'),
            fc.constantFrom(0, 16, 32, 48),
            fc.constantFrom('span_photo_x4', 'realplksr_nomoswebphoto_x4', 'localsr_quick_x4_v1'),
            fc.boolean(),
          )
          .map(([slot, x, modelId, renewed]) => new SyncPatchCommand(slot, x, modelId, renewed)),
        fc.constantFrom<PatchSlot>('a', 'b').map((slot) => new HoldPatchCommand(slot)),
        fc.constantFrom<PatchSlot>('a', 'b').map((slot) => new CancelSlotCommand(slot)),
        fc.constant(new UpdatePatchCommand()),
        fc
          .tuple(fc.nat({ max: 8 }), fc.boolean())
          .map(([pick, fail]) => new DeliverHostAnswerCommand(pick, fail)),
        fc.constantFrom(50, 100, 300, 400).map((ms) => new AdvanceTimersCommand(ms)),
      ],
      { maxCommands: 30 },
    );

    await fc.assert(
      fc.asyncProperty(commandsArb, async (cmds) => {
        requestPatchPreview.mockReset();
        cancelPatchPreview.mockReset().mockResolvedValue(undefined);

        const model: PreviewModel = {
          installed: 'all',
          wantedKey: { a: '', b: '' },
          sentGen: { a: 0, b: 0 },
          latestEligibleCallId: { a: null, b: null },
          latestRequestErrored: { a: false, b: false },
          funnel: { a: emptyFunnel(), b: emptyFunnel() },
          inFlight: [],
          nextCallId: 0,
          lastRegionX: { a: 0, b: 0 },
          lastModel: { a: 'span_photo_x4', b: 'span_photo_x4' },
          expectRedo: { a: false, b: false },
        };

        const real: PreviewReal = {
          square: null as unknown as PreviewSquare,
          pending: { a: false, b: false },
          errors: { a: '', b: '' },
          patchStates: { a: undefined, b: undefined },
          isOpen: true,
        };

        real.square = new PreviewSquare({
          isOpen: () => real.isOpen,
          patchState: (slot) => real.patchStates[slot],
          setPending: (value) => {
            real.pending = value;
          },
          setErrors: (value) => {
            real.errors = value;
          },
          onWantedKeyChange: () => {},
          onAnsweredKeyChange: () => {},
          onSettleTimersChange: () => {},
        });

        requestPatchPreview.mockImplementation((payload) => {
          const slot = payload.slot as PatchSlot;
          const callId = ++model.nextCallId;
          model.sentGen[slot] += 1;
          model.latestEligibleCallId[slot] = callId;
          model.latestRequestErrored[slot] = false;
          model.funnel[slot].requested += 1;
          const key = patchRequestKey({
            mediaId: payload.mediaId,
            slot,
            region: payload.region,
            frameIndex: payload.frameIndex ?? undefined,
            input: payload.input,
            replace: payload.replace ?? undefined,
            alternative: payload.alternative ?? undefined,
            stageLimit: payload.stageLimit ?? undefined,
          });
          let resolve!: () => void;
          let reject!: (error: Error) => void;
          const promise = new Promise<void>((res, rej) => {
            resolve = res;
            reject = rej;
          });
          model.inFlight.push({
            callId,
            slot,
            key,
            sentGen: model.sentGen[slot],
            resolve,
            reject,
            settled: false,
          });
          return promise;
        });

        await fc.asyncModelRun(() => ({ model, real }), cmds);

        // If a slot was held (simulating plan recompute / engine restart), re-sync its wanted state
        // and verify PreviewSquare resends immediately via its patchRedo path.
        for (const slot of ['a', 'b'] as const) {
          if (model.expectRedo[slot] && model.wantedKey[slot] !== '') {
            const beforeCount = model.funnel[slot].requested;
            model.expectRedo[slot] = false;
            real.square.syncPatch(
              slot,
              makePatchWanted(slot, model.lastRegionX[slot], model.lastModel[slot]),
              model.installed,
            );
            expect(model.funnel[slot].requested).toBe(beforeCount + 1);
          }
        }

        // Flush debounce timers so any queued wanted patch is actually sent.
        await vi.advanceTimersByTimeAsync(500);

        // Settle all remaining in-flight promises in reverse order (worst-case reordering).
        const remaining = model.inFlight.filter((call) => !call.settled).reverse();
        for (const call of remaining) {
          await settleDeferredCall(model, real, call, false);
        }

        // Drain settle timers (300 ms).
        await vi.advanceTimersByTimeAsync(400);

        assertPreviewInvariants(model, real, true);
        real.square.clearRequestTimers();
      }),
      { seed: PR_SEED + 1, numRuns: 60 },
    );
  });

  it('drops stale generation answers in createPlanClient and createStartEstimate under reordered responses (M1)', async () => {
    const scalesArb = fc.array(
      fc.record({
        scale: fc.constantFrom<1 | 2 | 4>(1, 2, 4),
        clear: fc.boolean(),
        failResponse: fc.boolean(),
      }),
      { minLength: 3, maxLength: 14 },
    );

    await fc.assert(
      fc.asyncProperty(scalesArb, async (steps) => {
        const snapshot = demoSnapshot();
        const planCalls: AsyncCall<string>[] = [];
        let planState: PlanState = { status: 'loading', stages: [], first: true };
        let planSeq = 0;

        const planClient = createPlanClient((_snap, settings) => {
          const id = ++planSeq;
          const key = `scale-${settings.output_scale}`;
          return new Promise((resolve, reject) => {
            planCalls.push({
              id,
              key,
              resolve: (label) =>
                resolve([
                  {
                    kind: 'upscale',
                    role: 'primary',
                    label,
                    installed: true,
                    canDownload: false,
                    needsFile: false,
                    sizeBytes: 0,
                  },
                ]),
              reject,
              settled: false,
            });
          });
        });
        const unsubPlan = planClient.state.subscribe((next) => {
          planState = next;
        });

        const estimateCalls: AsyncCall<number | null>[] = [];
        let currentSeconds: number | null = null;
        let estSeq = 0;
        const estimateClient = createStartEstimate((_ids, input) => {
          const id = ++estSeq;
          const key = `scale-${input.output_scale}`;
          return new Promise<number | null>((resolve, reject) => {
            estimateCalls.push({ id, key, resolve, reject, settled: false });
          });
        }, 50);
        const unsubEst = estimateClient.seconds.subscribe((next) => {
          currentSeconds = next;
        });

        let newestScale: 1 | 2 | 4 = 2;
        let newestEstimateCleared = false;

        for (const step of steps) {
          newestScale = step.scale;
          const settings = { ...snapshot.settings, output_scale: step.scale };
          planClient.request(snapshot, settings);

          if (step.clear) {
            newestEstimateCleared = true;
            estimateClient.want(null);
          } else {
            newestEstimateCleared = false;
            const input = buildStartInput(settings, {
              mediaIds: ['media-1'],
              task: 'upscale',
              batchMode: false,
            });
            estimateClient.want({ mediaIds: ['media-1'], input, stamp: `v-${step.scale}` });
          }

          await vi.advanceTimersByTimeAsync(60);

          // Deliver oldest unsettled estimate response out of order when multiple exist.
          const openEst = estimateCalls.filter((c) => !c.settled);
          if (openEst.length >= 2) {
            const stale = openEst[0];
            stale.settled = true;
            if (step.failResponse) stale.reject(new Error('stale estimate error'));
            else stale.resolve(999);
            await vi.advanceTimersByTimeAsync(0);
            expect(currentSeconds).not.toBe(999);
          }
        }

        // Resolve all remaining plan calls in reverse order (stale after newest).
        while (planCalls.some((c) => !c.settled)) {
          for (const call of [...planCalls].reverse()) {
            if (call.settled) continue;
            call.settled = true;
            call.resolve(call.key);
            await vi.advanceTimersByTimeAsync(0);
          }
        }
        const finalPlan = await planClient.settled();
        expect(finalPlan.status).toBe('ready');
        if (finalPlan.status === 'ready') {
          expect(finalPlan.stages[0]?.label).toBe(`scale-${newestScale}`);
        }
        expect(planState.status).toBe('ready');

        // Resolve all remaining estimate calls in reverse order.
        for (const call of [...estimateCalls].reverse()) {
          if (call.settled) continue;
          call.settled = true;
          const scale = Number(call.key.replace('scale-', ''));
          call.resolve(scale * 10);
          await vi.advanceTimersByTimeAsync(0);
        }

        if (newestEstimateCleared) {
          expect(currentSeconds).toBeNull();
        } else {
          expect(currentSeconds).toBe(newestScale * 10);
        }

        unsubPlan();
        unsubEst();
        estimateClient.dispose();
      }),
      { seed: PR_SEED + 2, numRuns: 50 },
    );
  });
});
