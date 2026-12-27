import { backendDetail, editProgressDetail } from './backendText';
import { formatDuration } from './format';
import {
  benchmarkNumber,
  benchmarkProgressDetail,
  benchmarkRecommendation,
  benchmarkStageDetail,
} from './benchmarkStatus';
import { translate, type MessageKey, type Translator } from './i18n';
import { stepName, type StepNameSettings } from './jobSteps';
import { enhancesAtSameSize } from './photoBundles';
import { modelDisplayName } from './modelNames';
import { plainError } from './plainError';
import { keptTilesText, keptVideoText } from './unfinished';
import type {
  AppSnapshot,
  CatalogModel,
  JobRecord,
  JobStep,
  MediaItem,
  ModelDownloadStatus,
  RuntimeStatus,
  SavingResult,
  WorkerEnvelope,
} from './types';

function setJobStatus(
  jobs: readonly JobRecord[],
  jobId: string,
  status: JobRecord['status'],
): JobRecord[] | null {
  if (!jobId) return null;
  const idx = jobs.findIndex((job) => job.id === jobId);
  if (idx < 0 || jobs[idx].status === status) return null;
  const copy = jobs.slice();
  copy[idx] = { ...copy[idx], status };
  return copy;
}

const PLAIN_ROUTE_CONFIRMATION =
  /^[^\s,]+ runs on (?:the Neural Engine(?: and the GPU \(Core ML\))?|the GPU(?: \(Core ML\))?|(?:[^,;()]|\((?:R|TM|C)\))+(?:\s*\((?:iGPU|dGPU|DirectML|OpenVINO|QNN|NPU|Metal|CUDA|ROCm|XPU)\))*)\.$/;

interface AutomaticCpuFallbackPattern {
  pattern: RegExp;
  key: MessageKey;
  params: (match: RegExpExecArray, model: string) => Record<string, string>;
}

const AUTOMATIC_CPU_FALLBACKS: readonly AutomaticCpuFallbackPattern[] = [
  {
    pattern:
      /^(.+?) runs on the CPU because (.+) was slower \((\d+) ms against (\d+) ms per tile\)\.$/,
    key: 'worker.detail.automaticCpuSlower',
    params: (m, model) => ({ model, device: m[2], gpu: m[3], cpu: m[4] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because (.+) gives different results\.$/,
    key: 'worker.detail.automaticCpuParity',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because a test run on (.+) crashed\.$/,
    key: 'worker.detail.automaticCpuPreflight',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because (.+) did not finish a test run within five minutes\.$/,
    key: 'worker.detail.automaticCpuTimeout',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because (.+) stopped responding during inference earlier\.$/,
    key: 'worker.detail.automaticCpuTileTimeout',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because (.+) did not finish preparing it earlier\.$/,
    key: 'worker.detail.automaticCpuCompileTimeout',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because (.+) is still preparing an earlier model\.$/,
    key: 'worker.detail.automaticCpuPrepareBusy',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern:
      /^(.+?) runs on the CPU because (.+) did not finish preparing it within five minutes\.$/,
    key: 'worker.detail.automaticCpuPrepareTimeout',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because the compiler for (.+) is not installed\.$/,
    key: 'worker.detail.automaticCpuNpuCompilerMissing',
    params: (m, model) => ({ model, device: m[2] }),
  },
  {
    pattern: /^(.+?) runs on the CPU because the engine crashed on (.+) earlier\.$/,
    key: 'worker.detail.automaticCpuEngineCrash',
    params: (m, model) => ({ model, device: m[2] }),
  },
];

function matchesFallbackTemplate(message: string, template: string): boolean {
  const parts = template.split('\u0000');
  if (parts.length < 2) return false;
  let cursor = 0;
  for (let i = 0; i < parts.length; i += 1) {
    const part = parts[i];
    if (!part) continue;
    if (i === 0) {
      if (!message.startsWith(part)) return false;
      cursor = part.length;
    } else if (i === parts.length - 1) {
      if (!message.endsWith(part) || message.length - part.length < cursor) return false;
    } else {
      const found = message.indexOf(part, cursor);
      if (found < 0) return false;
      cursor = found + part.length;
    }
  }
  return true;
}

/** The hardware note can arrive as an engine sentence or already have been translated. */
export function automaticCpuFallbackShown(message: string, tr: Translator = translate): boolean {
  if (AUTOMATIC_CPU_FALLBACKS.some(({ pattern }) => pattern.test(message))) return true;
  const placeholderParams = {
    model: '\u0000',
    device: '\u0000',
    gpu: '\u0000',
    cpu: '\u0000',
  };
  return AUTOMATIC_CPU_FALLBACKS.some(({ key }) =>
    matchesFallbackTemplate(message, tr(key, placeholderParams)),
  );
}

const NPU_PREPARING_MESSAGE =
  /^(?:(?:Preparing|Compiling|Converting) the model for .+?\((?:NPU|QNN)\)|(?:Preparing|Compiling|Converting) (?:the model|[A-Za-z0-9_-]+) for (?:the )?NPU)(?:\.|…|$)/;

function activeJobModelName(snapshot: AppSnapshot, tr: Translator = translate): string {
  const first = jobModelsInOrder(snapshot)[0];
  return first
    ? modelDisplayName(snapshot, first.model_id, false, tr)
    : tr('worker.detail.theModel');
}

function isNpuPreparingText(text: string, tr: Translator = translate): boolean {
  if (text.endsWith('for the NPU…')) return true;
  const template = tr('worker.detail.preparingNpu', { model: '\u0000' });
  const [prefix = '', suffix = ''] = template.split('\u0000');
  return Boolean(
    (prefix || suffix) &&
    text.startsWith(prefix) &&
    text.endsWith(suffix) &&
    text.length >= prefix.length + suffix.length,
  );
}

/** The engine's line while it reads a model file, as `backendDetail` words it (A2-08). */
function isModelReadingText(text: string, tr: Translator = translate): boolean {
  if (text === tr('backend.format.readingModel')) return true;
  const template = tr('backend.format.readingModelSlow', { elapsed: '\u0000', left: '\u0000' });
  const [prefix, , suffix] = template.split('\u0000');
  return Boolean(prefix && text.startsWith(prefix) && (!suffix || text.endsWith(suffix)));
}

function isStepTitleText(title: string, tr: Translator = translate): boolean {
  if (title.startsWith('Step ')) return true;
  const template = tr('worker.detail.stepTitle', { step: '\u0000', total: 0, name: '' });
  const prefix = template.split('\u0000')[0];
  return Boolean(prefix && title.startsWith(prefix));
}

const ARCH_ALIASES: Record<string, string> = {
  RealESRGAN: 'ESRGAN',
  RealPLKSR: 'PLKSR',
};

function canonicalArchitecture(arch: string): string {
  return ARCH_ALIASES[arch] ?? arch;
}

function jobModelsInOrder(snapshot: AppSnapshot): CatalogModel[] {
  const byId = new Map(snapshot.catalog.models.map((model) => [model.model_id, model]));
  const seen = new Set<string>();
  const ordered: CatalogModel[] = [];
  const pushId = (id?: string) => {
    if (!id || seen.has(id)) return;
    const model = byId.get(id);
    if (!model) return;
    seen.add(id);
    ordered.push(model);
  };
  const steps = snapshot.runtime.job_steps ?? [];
  for (const step of steps) if (step.state === 'running') pushId(step.model_id);
  for (const step of steps) pushId(step.model_id);
  const activeJob = snapshot.jobs.find((job) => job.id === snapshot.runtime.active_job_id);
  pushId(activeJob?.model_id);
  pushId(snapshot.settings.selected_model_id);
  for (const fix of snapshot.settings.fix_stages ?? []) pushId(fix.model_id);
  for (const step of snapshot.settings.step_stages ?? []) pushId(step.model_id);
  return ordered;
}

/**
 * Format an `engine_status` message for display:
 * 1. Plain `<name> runs on <unit>.` confirmations are suppressed (`null`).
 * 2. Architecture names are replaced with the running job's matching model name (or `this model`).
 */
export function formatEngineStatus(
  message: string,
  snapshot: AppSnapshot,
  tr: Translator = translate,
): string | null {
  const trimmed = message.trim();
  if (!trimmed) return '';
  for (const fallback of AUTOMATIC_CPU_FALLBACKS) {
    const matched = fallback.pattern.exec(trimmed);
    if (!matched) continue;
    const architecture = matched[1];
    const match = jobModelsInOrder(snapshot).find(
      (model) =>
        canonicalArchitecture(model.architecture) === canonicalArchitecture(architecture) ||
        modelDisplayName(snapshot, model.model_id, false, tr) === architecture,
    );
    const model = match
      ? modelDisplayName(snapshot, match.model_id, false, tr)
      : tr('worker.detail.thisModel');
    return tr(fallback.key, fallback.params(matched, model));
  }
  if (PLAIN_ROUTE_CONFIRMATION.test(trimmed)) return null;
  if (NPU_PREPARING_MESSAGE.test(trimmed)) {
    return tr('worker.detail.preparingNpu', { model: activeJobModelName(snapshot, tr) });
  }
  const archSet = new Set<string>(['PLKSR', 'ESRGAN', 'NERVE', 'HEART']);
  for (const model of snapshot.catalog.models) {
    if (
      model.architecture &&
      model.architecture !== 'Unknown' &&
      !model.architecture.includes(' ')
    ) {
      archSet.add(model.architecture);
    }
  }
  const ordered = [...archSet].sort((a, b) => b.length - a.length);
  if (!ordered.length) return trimmed;
  const escaped = ordered.map((arch) => arch.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const pattern = new RegExp(`(?<![A-Za-z0-9_-])(${escaped.join('|')})(?![A-Za-z0-9_-])`, 'g');
  const jobModels = jobModelsInOrder(snapshot);
  const replaced = trimmed.replace(pattern, (arch) => {
    const canonical = canonicalArchitecture(arch);
    const match = jobModels.find(
      (model) => canonicalArchitecture(model.architecture) === canonical,
    );
    return match
      ? modelDisplayName(snapshot, match.model_id, false, tr)
      : tr('worker.detail.thisModelInline');
  });
  return backendDetail(
    replaced.replace(/ runs on the GPU \(PyTorch\)\.$/, tr('worker.detail.runsOnGpuNotNeural')),
    tr,
  );
}
/** The settings step names read: Kandinsky ImageSR at the same size is `Enhance`. */
function stepSettings(snapshot: Pick<AppSnapshot, 'settings' | 'catalog'>): StepNameSettings {
  return {
    ...snapshot.settings,
    enhance: enhancesAtSameSize(snapshot.catalog, snapshot.settings),
  };
}

export function resultPreviewForSelectedMedia(snapshot: AppSnapshot): string {
  const selected = snapshot.media.find((media) => media.selected) ?? snapshot.media[0];
  if (!selected) return '';
  if (
    snapshot.jobs.some(
      (job) => job.id === snapshot.runtime.active_job_id && job.media_id === selected.id,
    )
  )
    return '';
  const completed = snapshot.jobs.find(
    (job) => job.media_id === selected.id && job.status === 'completed' && job.output_path,
  );
  if (
    completed &&
    snapshot.runtime.comparison_media_id === selected.id &&
    snapshot.runtime.comparison_output_path === completed.output_path
  ) {
    return snapshot.runtime.comparison_preview_data_url ?? '';
  }
  if (!snapshot.runtime.result_preview_data_url) return '';
  // Progressive tiles and video-frame thumbnails are useful while a job is
  // running, but they are not a completed result and must never enable the
  // before/after comparison.
  if (snapshot.runtime.active_job_id) return '';
  const owner = snapshot.jobs.find(
    (job) =>
      job.status === 'completed' &&
      Boolean(snapshot.runtime.last_output_path) &&
      job.output_path === snapshot.runtime.last_output_path,
  );
  return owner?.media_id === selected.id ? snapshot.runtime.result_preview_data_url : '';
}

// The host reserves its worker using an active id for a speed probe. It is not a queued job:
// keep Start available so the host can stop the probe and accept that job.
export function withoutProbeJob(state: AppSnapshot): AppSnapshot {
  const probe = state.runtime.speed_probe;
  return probe?.state === 'running' && state.runtime.active_job_id === probe.scope_key
    ? { ...state, runtime: { ...state.runtime, active_job_id: '' } }
    : state;
}

/** The finished-tile count of a completed tile; only the main model's tiles can be kept. */
export function withFinishedTiles(state: AppSnapshot, message: WorkerEnvelope): AppSnapshot {
  const completed = message.data.completed_tiles;
  const mainModel = state.runtime.main_model;
  if (typeof completed !== 'number' || (mainModel && mainModel !== 'running')) return state;
  return {
    ...state,
    runtime: {
      ...state.runtime,
      tiles_completed: Math.max(state.runtime.tiles_completed ?? 0, completed),
      tiles_total:
        typeof message.data.total_tiles === 'number'
          ? message.data.total_tiles
          : state.runtime.tiles_total,
    },
  };
}

const TERMINAL_JOB_EVENTS = ['job_completed', 'job_failed', 'job_cancelled'];

function upsertSaving(
  runtime: RuntimeStatus,
  jobId: string,
  patch: Partial<Omit<SavingResult, 'job_id'>> = {},
): void {
  if (!jobId) return;
  const list = runtime.saving ?? [];
  const index = list.findIndex((entry) => entry.job_id === jobId);
  if (index >= 0) {
    const current = list[index];
    const updated: SavingResult = {
      ...current,
      ...patch,
      width: patch.width !== undefined && patch.width > 0 ? patch.width : current.width,
      height: patch.height !== undefined && patch.height > 0 ? patch.height : current.height,
    };
    runtime.saving = list.map((entry, i) => (i === index ? updated : entry));
    return;
  }
  runtime.saving = [
    ...list,
    {
      job_id: jobId,
      width: patch.width ?? 0,
      height: patch.height ?? 0,
      preview_url: patch.preview_url ?? '',
      preview_width: patch.preview_width ?? 0,
      preview_height: patch.preview_height ?? 0,
    },
  ];
}

function updateSavingPreview(
  runtime: RuntimeStatus,
  jobId: string,
  patch: Partial<Omit<SavingResult, 'job_id'>>,
): boolean {
  const list = runtime.saving ?? [];
  const index = list.findIndex((entry) => entry.job_id === jobId);
  if (index < 0) return false;
  const current = list[index];
  const updated: SavingResult = {
    ...current,
    ...patch,
    width: patch.width !== undefined && patch.width > 0 ? patch.width : current.width,
    height: patch.height !== undefined && patch.height > 0 ? patch.height : current.height,
  };
  runtime.saving = list.map((entry, i) => (i === index ? updated : entry));
  return true;
}

function removeSaving(runtime: RuntimeStatus, jobId: string): SavingResult | undefined {
  if (!jobId || !runtime.saving?.length) return undefined;
  const ended = runtime.saving.find((entry) => entry.job_id === jobId);
  if (!ended) return undefined;
  runtime.saving = runtime.saving.filter((entry) => entry.job_id !== jobId);
  return ended;
}

/**
 * A photo batch is one queue item for the engine but several jobs here. The window
 * shows the photo that started last; the others (saving, or not started yet) only
 * change their own job row, which the next refresh brings. Mirrors the native host.
 */
export function applyWorkerEnvelope(snapshot: AppSnapshot, envelope: WorkerEnvelope): AppSnapshot {
  const id = String(envelope.data.job_id ?? '');
  const batch = snapshot.runtime.active_batch_job_ids ?? [];
  if (!id || !batch.includes(id)) return applyJobEnvelope(snapshot, envelope);
  const terminal = TERMINAL_JOB_EVENTS.includes(envelope.type);
  let next: AppSnapshot;
  if (id !== snapshot.runtime.active_job_id && envelope.type !== 'job_started') {
    if (envelope.type === 'engine_status' && envelope.data.saving === true) {
      next = { ...snapshot, runtime: { ...snapshot.runtime } };
      upsertSaving(next.runtime, id);
      return next;
    }
    if (envelope.type === 'result_picture_ready') {
      next = { ...snapshot, runtime: { ...snapshot.runtime } };
      upsertSaving(next.runtime, id, {
        width: Number(envelope.data.width ?? 0),
        height: Number(envelope.data.height ?? 0),
      });
      return next;
    }
    if (envelope.type === 'preview_ready' || envelope.type === 'preview_failed') {
      if (!snapshot.runtime.saving?.some((entry) => entry.job_id === id)) return snapshot;
      next = { ...snapshot, runtime: { ...snapshot.runtime } };
      if (envelope.type === 'preview_ready') {
        updateSavingPreview(next.runtime, id, {
          width: Number(envelope.data.width ?? 0),
          height: Number(envelope.data.height ?? 0),
          preview_url: previewUrlFromData(envelope.data),
          preview_width: Number(envelope.data.preview_width ?? 0),
          preview_height: Number(envelope.data.preview_height ?? 0),
        });
      } else {
        updateSavingPreview(next.runtime, id, {
          preview_url: '',
          preview_width: 0,
          preview_height: 0,
        });
      }
      return next;
    }
    if (!terminal) return snapshot;
    next = { ...snapshot, runtime: { ...snapshot.runtime } };
    removeSaving(next.runtime, id);
    const terminalStatus: JobRecord['status'] =
      envelope.type === 'job_cancelled'
        ? 'cancelled'
        : envelope.type === 'job_failed'
          ? 'failed'
          : 'completed';
    const updatedOffscreenJobs = setJobStatus(next.jobs, id, terminalStatus);
    if (updatedOffscreenJobs) next.jobs = updatedOffscreenJobs;
    if (envelope.type === 'job_completed') {
      // The result shown after the batch belongs to last_output_path.
      next.runtime.last_output_path = String(envelope.data.output_path ?? '');
      next.runtime.result_preview_data_url = '';
    }
  } else {
    next = applyJobEnvelope(snapshot, envelope);
  }
  if (terminal) leaveBatch(next.runtime, id, envelope.type === 'job_failed');
  return next;
}

/** While other photos remain the batch stays busy, showing the next one. */
function leaveBatch(runtime: AppSnapshot['runtime'], id: string, failed: boolean): void {
  const remaining = (runtime.active_batch_job_ids ?? []).filter((member) => member !== id);
  runtime.active_batch_job_ids = remaining;
  if (!remaining.length || (runtime.active_job_id && runtime.active_job_id !== id)) return;
  runtime.active_job_id = remaining[0];
  runtime.progress = 0;
  runtime.elapsed_seconds = 0;
  runtime.estimated_remaining_seconds = 0;
  runtime.result_preview_data_url = '';
  runtime.job_steps = [];
  // A failure stays on the status line until the next photo starts.
  if (failed) return;
  runtime.status_title = translate('statusBar.processing');
  runtime.status_detail = translate('worker.detail.batchFinishingOthers');
}

/** What a stopped job kept, for the status line: "2 frames", "0:42", "12 of 40 tiles". */
function keptPart(snapshot: AppSnapshot, envelope: WorkerEnvelope): string {
  const data = envelope.data;
  if (envelope.type === 'video_job_completed' || data.kept_seconds || data.kept_frames) {
    const job = snapshot.jobs.find((entry) => entry.id === String(data.job_id ?? ''));
    const media = snapshot.media.find((entry) => entry.id === job?.media_id);
    return keptVideoText({
      seconds: Number(data.kept_seconds ?? 0),
      frames: Number(data.kept_frames ?? 0),
      fps: Number(data.output_fps ?? 0) || media?.fps || 0,
    });
  }
  if (data.finished_tiles === undefined) return '';
  const finished = Array.isArray(data.finished_tiles)
    ? data.finished_tiles.length
    : Number(data.finished_tiles);
  return keptTilesText(finished, Number(data.total_tiles ?? 0));
}

function workerEventError(data: Record<string, unknown>, fallbackKey: MessageKey): string {
  if (typeof data.error_code === 'string' && data.error_code) {
    return plainError(
      {
        code: data.error_code,
        params: data.error_params,
        detail: typeof data.error_message === 'string' ? data.error_message : undefined,
      },
      translate(fallbackKey),
    ).message;
  }
  return backendDetail(String(data.error_message ?? translate(fallbackKey)));
}

function deflickeringTitle(): string {
  return translate('workerStage.deflickering');
}

/**
 * De-flicker runs three frames behind the upscaler, one frame between two of its frames, so
 * frame events keep coming after it until the last frame. Once it names the status line,
 * they move the counts and the progress but leave the line to it: otherwise the title
 * would switch back and forth with every frame.
 */
function framesNameTheStatus(runtime: RuntimeStatus): boolean {
  return runtime.status_title !== deflickeringTitle() && runtime.status_title !== 'De-flickering';
}

/**
 * The position in `job_steps` of the stage a message reports, when the steps describe
 * the stages the engine runs. Mirrors `job_step_index` in `desktop/src-tauri/src/worker.rs`:
 * steps with `skipped_before_start` were never sent to the engine and are skipped when
 * mapping `stage_index`.
 */
function jobStepIndex(runtime: RuntimeStatus, data: Record<string, unknown>): number | null {
  const count = data.stage_count;
  const index = data.stage_index;
  const jobId = typeof data.job_id === 'string' ? data.job_id : '';
  if (
    typeof count !== 'number' ||
    !Number.isInteger(count) ||
    count <= 0 ||
    typeof index !== 'number' ||
    !Number.isInteger(index) ||
    index < 0 ||
    index >= count ||
    runtime.active_job_id !== jobId
  ) {
    return null;
  }
  const activeIndices: number[] = [];
  for (const [i, step] of (runtime.job_steps ?? []).entries()) {
    if (!step.skipped_before_start) activeIndices.push(i);
  }
  if (activeIndices.length !== count) return null;
  return activeIndices[index] ?? null;
}

function previewUrlFromData(data: Record<string, unknown>): string {
  if (typeof data.preview_url === 'string' && data.preview_url) return data.preview_url;
  return typeof data.jpeg_base64 === 'string' && data.jpeg_base64
    ? `data:image/jpeg;base64,${data.jpeg_base64}`
    : '';
}

function updateMediaByPath(
  snapshot: AppSnapshot,
  mediaPath: unknown,
  update: (item: MediaItem) => MediaItem,
): AppSnapshot {
  const index = snapshot.media.findIndex((item) => item.path === mediaPath);
  if (index < 0) return snapshot;
  return {
    ...snapshot,
    media: snapshot.media.map((item, i) => (i === index ? update(item) : item)),
  };
}

function applyJobEnvelope(snapshot: AppSnapshot, envelope: WorkerEnvelope): AppSnapshot {
  // Tiles carry display-only pixels and coordinates. Returning the existing
  // snapshot avoids cloning media thumbnails, model metadata and job history
  // twice per tile; App.svelte composites the pixels on its bounded canvas.
  if (envelope.type === 'tile_update') return snapshot;

  const data = envelope.data;
  switch (envelope.type) {
    case 'capabilities_info':
      return {
        ...snapshot,
        capabilities: data as unknown as AppSnapshot['capabilities'],
      };
    case 'media_info':
      return updateMediaByPath(snapshot, data.media_path, (item) => ({
        ...item,
        width: Number(data.width ?? 0),
        height: Number(data.height ?? 0),
        frame_count: Number(data.frame_count ?? 0),
        fps: Number(data.fps ?? 0),
        duration_seconds: Number(data.duration_seconds ?? 0),
        hdr_format: data.hdr_format === 'HLG' || data.hdr_format === 'PQ' ? data.hdr_format : '',
        audio_warning: String(data.audio_warning ?? ''),
        preview_data_url: previewUrlFromData(data),
        probe_status: 'ready',
        probe_stage: undefined,
        probe_started_at: undefined,
        error: '',
      }));
    case 'media_probe_progress':
      return updateMediaByPath(snapshot, data.media_path, (item) => ({
        ...item,
        probe_started_at: item.probe_started_at ?? Date.now(),
        probe_stage: String(data.stage ?? 'opening'),
        probe_status: 'pending',
        error: '',
      }));
    case 'media_probe_failed':
      return updateMediaByPath(snapshot, data.media_path, (item) => ({
        ...item,
        probe_status: 'failed',
        probe_stage: undefined,
        probe_started_at: undefined,
        error: workerEventError(data, 'errors.probe.cannotOpen'),
      }));
  }

  const eventJobId = String(data.job_id ?? '');
  if (
    snapshot.runtime.active_job_id &&
    eventJobId &&
    eventJobId !== snapshot.runtime.active_job_id &&
    envelope.type !== 'job_started' &&
    envelope.type !== 'benchmark_started'
  ) {
    return snapshot;
  }

  // Structural sharing: copy only snapshot and runtime for runtime-mutating events so
  // large media arrays and base64 previews keep their object identities.
  const next: AppSnapshot = { ...snapshot, runtime: { ...snapshot.runtime } };
  if (
    [
      'progress',
      'video_tile_progress',
      'video_frame_started',
      'video_frame_completed',
      'video_stage_progress',
    ].includes(envelope.type) &&
    (next.runtime.hardware_note.includes(' s so far;') ||
      isModelReadingText(next.runtime.hardware_note) ||
      isNpuPreparingText(next.runtime.hardware_note))
  )
    next.runtime.hardware_note = '';
  switch (envelope.type) {
    case 'worker_ready':
      next.runtime.worker = 'negotiating';
      if (next.runtime.downloads?.some((item) => item.phase === 'preparing')) {
        syncPrimaryDownload(
          next.runtime,
          next.runtime.downloads.filter((item) => item.phase !== 'preparing'),
        );
      }
      break;
    case 'engine_info':
      next.engine = data as unknown as AppSnapshot['engine'];
      next.runtime.worker = 'ready';
      if (next.runtime.downloads?.some((item) => item.phase === 'preparing')) {
        syncPrimaryDownload(
          next.runtime,
          next.runtime.downloads.filter((item) => item.phase !== 'preparing'),
        );
      }
      break;
    case 'job_started':
      if (next.runtime.active_job_id !== String(data.job_id ?? '')) {
        next.runtime.frames_processed = 0;
        next.runtime.total_frames = 0;
        next.runtime.tiles_completed = 0;
        next.runtime.tiles_total = 0;
        next.runtime.main_model = '';
        next.runtime.can_keep_partial = undefined;
        next.runtime.job_steps = [];
      }
      next.runtime.last_steps = null;
      if (Array.isArray(data.job_steps)) {
        next.runtime.job_steps = (data.job_steps as JobStep[]).map((step) => ({ ...step }));
      }
      // The host adds its decision about keeping a stopped job's finished part.
      if (typeof data.can_keep_partial === 'boolean')
        next.runtime.can_keep_partial = data.can_keep_partial;
      next.runtime.active_job_id = String(data.job_id ?? '');
      next.runtime.video_memory = undefined;
      next.runtime.status_title = translate('statusBar.processing');
      next.runtime.status_detail = translate('worker.detail.preparingSelected');
      next.runtime.progress = 0;
      next.runtime.elapsed_seconds = 0;
      next.runtime.estimated_remaining_seconds = 0;
      next.runtime.throughput = 0;
      next.runtime.throughput_unit = 'tiles/s';
      next.runtime.active_tile_size = 0;
      next.runtime.result_preview_data_url = '';
      next.runtime.hardware_note = '';
      break;
    case 'stage_started': {
      const jobId = String(data.job_id ?? '');
      if (next.runtime.active_job_id && jobId && jobId !== next.runtime.active_job_id) break;
      const stageIndex = Number(data.stage_index ?? 0);
      const count = Number(data.stage_count ?? 1);
      const index = jobStepIndex(next.runtime, data);
      if (index !== null && next.runtime.job_steps) {
        next.runtime.job_steps = next.runtime.job_steps.map((step, i) => {
          if (i < index && (step.state === 'waiting' || step.state === 'running')) {
            return { ...step, state: 'done' };
          }
          if (i === index) {
            return { ...step, state: 'running' };
          }
          return step;
        });
      }
      const step = index !== null ? next.runtime.job_steps?.[index] : undefined;
      const kind = String(step?.kind || data.step || data.stage_kind || '');
      const fix = String(step?.fix || data.fix || '');
      const activeJob = next.jobs.find((job) => job.id === (jobId || next.runtime.active_job_id));
      const isVideo = activeJob
        ? activeJob.media_kind === 'video'
        : snapshot.settings.task === 'video';
      const name = stepName({ kind, fix }, stepSettings(snapshot), isVideo);
      const modelId = String(step?.model_id || data.model_id || '');
      // Only the main model's finished tiles can be kept; after it, the whole result can.
      // An engine that does not say which stage is the main model counts every stage's.
      if (typeof data.primary === 'boolean') {
        const after = next.runtime.main_model === 'running' || next.runtime.main_model === 'done';
        next.runtime.main_model = data.primary ? 'running' : after ? 'done' : 'waiting';
      }
      // A new stage starts its tiles again: none of them is finished yet.
      next.runtime.progress = 0;
      if (next.runtime.main_model !== 'done') {
        next.runtime.tiles_completed = 0;
        next.runtime.tiles_total = 0;
      }
      next.runtime.status_title =
        count > 1
          ? translate('worker.detail.stepTitle', { step: stageIndex + 1, total: count, name })
          : kind === 'edit'
            ? translate('native.tray.action.editing')
            : translate('native.tray.action.enhancing');
      next.runtime.status_detail = translate('worker.detail.preparingModel', {
        model: modelDisplayName(snapshot, modelId),
      });
      break;
    }
    case 'stage_completed': {
      const jobId = String(data.job_id ?? '');
      if (next.runtime.active_job_id && jobId && jobId !== next.runtime.active_job_id) break;
      const index = jobStepIndex(next.runtime, data);
      if (index !== null && next.runtime.job_steps) {
        next.runtime.job_steps = next.runtime.job_steps.map((step, i) =>
          i === index && (step.state === 'waiting' || step.state === 'running')
            ? { ...step, state: 'done' }
            : step,
        );
      }
      const step = index !== null ? next.runtime.job_steps?.[index] : undefined;
      const kind = String(step?.kind || data.step || data.stage_kind || '');
      const fix = String(step?.fix || data.fix || '');
      const activeJob = next.jobs.find((job) => job.id === (jobId || next.runtime.active_job_id));
      const isVideo = activeJob
        ? activeJob.media_kind === 'video'
        : snapshot.settings.task === 'video';
      const name = stepName({ kind, fix }, stepSettings(snapshot), isVideo);
      next.runtime.status_detail = translate('worker.detail.stageDone', { name });
      break;
    }
    case 'stage_result': {
      const jobId = String(data.job_id ?? '');
      if (next.runtime.active_job_id && jobId && jobId !== next.runtime.active_job_id) break;
      const index = jobStepIndex(next.runtime, data);
      if (index !== null && next.runtime.job_steps) {
        const skipped = Boolean(data.skipped);
        const note = typeof data.note === 'string' ? data.note : '';
        const previewUrl = skipped ? '' : previewUrlFromData(data);
        const kept = typeof data.kept === 'boolean' ? data.kept : Boolean(data.image_path);
        next.runtime.job_steps = next.runtime.job_steps.map((step, i) =>
          i === index
            ? {
                ...step,
                state: skipped ? 'skipped' : 'done',
                note: note || step.note,
                preview_url: previewUrl || step.preview_url,
                kept: kept || step.kept,
              }
            : step,
        );
      }
      break;
    }
    case 'progress':
      next.runtime.progress = Number(data.percentage ?? 0);
      // An Edit counts steps; only tiles can be kept when a photo is stopped. A message
      // that names a phase without a count leaves the count as it was.
      if (
        data.unit !== 'steps' &&
        typeof data.completed_tiles === 'number' &&
        (!next.runtime.main_model || next.runtime.main_model === 'running')
      ) {
        next.runtime.tiles_completed = Math.max(
          next.runtime.tiles_completed ?? 0,
          data.completed_tiles,
        );
        if (typeof data.total_tiles === 'number') next.runtime.tiles_total = data.total_tiles;
      }
      // In a job of several stages the title keeps which one runs (two fixes can both be
      // "Restoring"); a one-stage job reads "Enhancing" as before.
      if (data.unit === 'steps')
        next.runtime.status_title = translate('native.tray.action.editing');
      else if (
        !isStepTitleText(next.runtime.status_title) &&
        (!next.runtime.status_title.includes(' · stage ') ||
          next.runtime.status_title.endsWith(' 1/1'))
      )
        next.runtime.status_title = translate('native.tray.action.enhancing');
      // Editing names its phase; most of an edit happens outside the steps. A named phase (such
      // as writing the result) keeps its countdown too.
      {
        const rawDetail = data.detail ? String(data.detail) : '';
        const isSavingDetail = /^saving the result\b/i.test(rawDetail);
        const detail = editProgressDetail(data);
        const remaining = isSavingDetail ? 0 : Number(data.estimated_remaining_seconds ?? 0);
        const eta = remaining > 0 ? ` · ETA ≈ ${formatDuration(remaining)}` : '';
        next.runtime.status_detail = isSavingDetail
          ? translate('workerStage.savingResult')
          : detail
            ? eta
              ? `${detail.replace(/\.$/, '')}${eta}`
              : detail
            : `${translate(
                data.unit === 'steps'
                  ? 'worker.detail.stepsProgress'
                  : 'worker.detail.tilesProgress',
                { done: Number(data.completed_tiles ?? 0), total: Number(data.total_tiles ?? 0) },
              )}${eta}`;
        next.runtime.estimated_remaining_seconds = remaining;
      }
      next.runtime.elapsed_seconds = Number(data.elapsed_seconds ?? 0);
      next.runtime.throughput =
        next.runtime.elapsed_seconds > 0
          ? Number(data.completed_tiles ?? 0) / next.runtime.elapsed_seconds
          : 0;
      next.runtime.throughput_unit = data.unit === 'steps' ? 'steps/s' : 'tiles/s';
      next.runtime.active_tile_size = Number(data.active_tile_size ?? 0);
      next.runtime.device_free_memory = Number(data.device_free_memory ?? 0);
      next.runtime.device_allocated_memory = Number(data.device_allocated_memory ?? 0);
      next.runtime.live_system_ram_available = Number(data.system_ram_available ?? 0);
      next.runtime.live_memory_pressure_percent = Number(data.system_memory_pressure_percent ?? 0);
      break;
    case 'video_tile_progress': {
      const frame = Number(data.frame_index ?? 0);
      const done = Number(data.completed_tiles ?? 0);
      const count = Number(data.total_tiles ?? 0);
      const total = Number(data.total_frames ?? 0);
      const fraction = frame + (count > 0 ? done / count : 0);
      const remaining = Number(data.estimated_remaining_seconds ?? 0);
      // The frames before this one are finished, even when their own completed
      // message was coalesced away by a newer pulse.
      next.runtime.frames_processed = Math.max(next.runtime.frames_processed ?? 0, frame);
      next.runtime.progress = total > 0 ? (fraction / total) * 100 : 0;
      if (framesNameTheStatus(next.runtime)) {
        next.runtime.status_title = translate('statusBar.status.enhancingVideo');
        const framePart = translate('worker.detail.frameOf', {
          frame: frame + 1,
          total: total || '?',
        });
        const tilePart =
          count > 1 && done > 0
            ? ` · ${translate('worker.detail.tileOf', { done: Math.min(done, count), total: count })}`
            : '';
        const tailPart =
          remaining > 0
            ? `ETA ≈ ${formatDuration(remaining)}`
            : fraction > 0
              ? translate('worker.detail.finishingFrame')
              : translate('worker.detail.measuringFirstTile');
        next.runtime.status_detail = `${framePart}${tilePart} · ${tailPart}`;
      }
      next.runtime.elapsed_seconds = Number(data.elapsed_seconds ?? 0);
      next.runtime.estimated_remaining_seconds = remaining;
      next.runtime.active_tile_size = Number(data.active_tile_size ?? 0);
      next.runtime.throughput_unit = 'frames/s';
      break;
    }
    case 'video_memory':
      if (String(data.job_id ?? '') !== next.runtime.active_job_id) break;
      next.runtime.video_memory = data as unknown as AppSnapshot['runtime']['video_memory'];
      if (data.gpu_sample_available) {
        next.runtime.device_free_memory = Number(data.device_free_memory ?? 0);
        next.runtime.device_allocated_memory = Number(data.device_allocated_memory ?? 0);
      }
      next.runtime.live_system_ram_available = Number(data.system_ram_available ?? 0);
      break;
    case 'video_stage_progress': {
      if (String(data.job_id ?? '') !== next.runtime.active_job_id) break;
      if (data.stage === 'deflickering') {
        // Between two upscaled frames: the progress and the estimate stay as they are.
        const eta = next.runtime.estimated_remaining_seconds;
        next.runtime.status_title = deflickeringTitle();
        next.runtime.status_detail = `${translate('worker.detail.frameOf', {
          frame: Number(data.completed ?? 0),
          total: Number(data.total ?? 0),
        })}${eta > 0 ? ` · ETA ≈ ${formatDuration(eta)}` : ''}`;
        break;
      }
      const labelKeys: Record<string, MessageKey> = {
        verifying_model: 'workerStage.verifyingModel',
        external_decode: 'workerStage.externalDecode',
        external_encode: 'workerStage.externalEncode',
        loading_audio_denoise: 'workerStage.loadingAudioDenoise',
        audio_denoise: 'workerStage.audioDenoise',
        loading_model: 'workerStage.loadingModel',
        reading_frames: 'workerStage.readingFrames',
        preparing_clip: 'workerStage.preparingClip',
        encoding: 'workerStage.encoding',
        enhancing: 'workerStage.enhancing',
        decoding: 'workerStage.decoding',
        finishing: 'workerStage.finishing',
        saving: 'workerStage.saving',
        colour_preparing: 'backend.stage.colourPreparing',
        partial_finalizing: 'backend.stage.partialFinalizing',
        loading_interpolation: 'backend.stage.loadingInterpolation',
      };
      const stageKey = labelKeys[String(data.stage)];
      next.runtime.status_title = stageKey
        ? translate(stageKey)
        : translate('workerStage.processingVideo');
      const count = Number(data.total ?? 0);
      const totalFrames = Number(data.total_frames ?? 0);
      // A newer phase can coalesce away the preceding frame-completed pulse.
      // Carry its measured ETA and frame count in every temporal phase event.
      if (data.frames_processed !== undefined)
        next.runtime.frames_processed = Number(data.frames_processed);
      if (data.total_frames !== undefined) next.runtime.total_frames = Number(data.total_frames);
      if (data.frames_processed !== undefined && totalFrames > 0)
        next.runtime.progress = (Number(data.frames_processed) / totalFrames) * 100;
      if (data.estimated_remaining_seconds !== undefined)
        next.runtime.estimated_remaining_seconds = Number(data.estimated_remaining_seconds);
      const steps = count > 0 ? `${Number(data.completed ?? 0)} / ${count} · ` : '';
      const frames =
        totalFrames > 0
          ? `${translate('worker.detail.fromFrameOf', {
              frame: Number(data.frame_index ?? 0) + 1,
              total: totalFrames,
            })} · `
          : '';
      next.runtime.status_detail = `${steps}${frames}${next.runtime.estimated_remaining_seconds > 0 ? `ETA ≈ ${formatDuration(next.runtime.estimated_remaining_seconds)}` : translate('worker.detail.measuringFirstClip')}`;
      if (data.stage === 'audio_denoise') {
        const completed = Number(data.completed ?? 0);
        if (count > 0 && totalFrames === 0)
          next.runtime.progress = Math.max(0, Math.min(100, (completed / count) * 100));
        const chunkText =
          count > 0
            ? translate('worker.detail.chunkOf', { done: completed, total: count })
            : translate('workerStage.cleaningSpeechAudio');
        next.runtime.status_detail =
          next.runtime.estimated_remaining_seconds > 0
            ? `${chunkText} · ETA ≈ ${formatDuration(next.runtime.estimated_remaining_seconds)}`
            : chunkText;
        next.runtime.throughput_unit = '';
      } else {
        if (data.stage === 'saving') {
          next.runtime.estimated_remaining_seconds = 0;
          next.runtime.status_detail = translate('workerStage.savingResult');
        } else if (data.stage === 'partial_finalizing') {
          next.runtime.estimated_remaining_seconds = 0;
          next.runtime.status_detail = translate('workerStage.savingFinishedPart');
        }
        next.runtime.throughput_unit = 'frames/s';
      }
      next.runtime.elapsed_seconds = Number(data.elapsed_seconds ?? 0);
      break;
    }
    case 'video_frame_started': {
      const frame = Number(data.frame_index ?? 0);
      const total = Number(data.total_frames ?? 0);
      next.runtime.total_frames = total;
      next.runtime.frames_processed = Math.max(next.runtime.frames_processed ?? 0, frame);
      if (total > 0) {
        const floor = Math.min(99, (next.runtime.frames_processed / total) * 100);
        next.runtime.progress = Math.max(next.runtime.progress, floor);
      }
      if (framesNameTheStatus(next.runtime)) {
        next.runtime.status_title = translate('statusBar.status.enhancingVideo');
        next.runtime.status_detail = `${translate('worker.detail.frameOf', {
          frame: frame + 1,
          total: total || '?',
        })} · ${next.runtime.estimated_remaining_seconds > 0 ? `ETA ≈ ${formatDuration(next.runtime.estimated_remaining_seconds)}` : translate('worker.detail.measuringFirstTile')}`;
      }
      break;
    }
    case 'video_frame_completed': {
      const done = Number(data.frames_processed ?? 0);
      const total = Number(data.total_frames ?? 0);
      next.runtime.frames_processed = done;
      next.runtime.total_frames = total;
      if (done > 0 && total > 0) next.runtime.progress = (done / total) * 100;
      const elapsed = Number(data.elapsed_seconds ?? 0);
      const remaining = Number(data.estimated_remaining_seconds ?? 0);
      if (framesNameTheStatus(next.runtime)) {
        next.runtime.status_title = translate('statusBar.status.enhancingVideo');
        next.runtime.status_detail = `${translate('worker.detail.frameOf', {
          frame: done,
          total: total || '?',
        })}${remaining > 0 ? ` · ETA ≈ ${formatDuration(remaining)}` : ''}`;
      }
      if (done > 0 && elapsed > 0) {
        next.runtime.elapsed_seconds = elapsed;
        next.runtime.estimated_remaining_seconds = remaining;
        next.runtime.throughput = done / elapsed;
        next.runtime.throughput_unit = 'frames/s';
      }
      {
        const preview = previewUrlFromData(data);
        if (preview) {
          next.runtime.result_preview_data_url = preview;
        }
      }
      break;
    }
    case 'live_preview_frame':
      if (
        String(data.job_id ?? '') === next.runtime.active_job_id &&
        String(data.preview_kind ?? '') === 'video'
      ) {
        const preview = previewUrlFromData(data);
        if (preview) {
          next.runtime.result_preview_data_url = preview;
        }
      }
      break;
    case 'benchmark_started':
      next.runtime.active_job_id = String(data.job_id ?? '');
      // A route note from an ended job (one a killed engine never finished) is not this one's.
      next.runtime.hardware_note = '';
      next.runtime.video_memory = undefined;
      next.runtime.status_title = translate('statusBar.status.benchmarkRunning');
      next.runtime.status_detail =
        String(data.workload_version ?? '').startsWith('localsr-benchmark-v2') ||
        String(data.workload_version ?? '').startsWith('localsr-benchmark-v3') ||
        String(data.workload_version ?? '').startsWith('localsr-benchmark-v4')
          ? translate('worker.benchmark.multiDeviceStart', {
              phases: benchmarkNumber(Number(data.measured_frame_count ?? 0)),
            })
          : translate('worker.benchmark.warmup', {
              count: Number(data.warmup_count ?? 0),
              formatted: benchmarkNumber(Number(data.warmup_count ?? 0)),
              frames: benchmarkNumber(Number(data.measured_frame_count ?? 0)),
            });
      next.runtime.progress = 0;
      break;
    case 'benchmark_progress':
      next.runtime.progress = Number(data.percentage ?? 0);
      next.runtime.status_title = translate('statusBar.status.benchmarkRunning');
      next.runtime.status_detail = benchmarkProgressDetail(
        String(data.stage ?? ''),
        Number(data.completed_frames ?? 0),
        Number(data.total_frames ?? 0),
      );
      break;
    case 'benchmark_stage_started':
    case 'benchmark_stage_progress':
    case 'benchmark_stage_completed': {
      const event = envelope.type.replace('benchmark_stage_', '');
      next.runtime.progress = Number(data.percentage ?? 0);
      next.runtime.status_title = translate('statusBar.status.benchmarkRunning');
      next.runtime.status_detail = benchmarkStageDetail(
        String(data.stage ?? ''),
        event,
        Number(data.completed_units ?? 0),
        Number(data.total_units ?? 0),
      );
      break;
    }
    case 'benchmark_completed':
      next.runtime.active_job_id = '';
      next.runtime.progress = 100;
      next.runtime.status_title = translate('statusBar.status.benchmarkComplete');
      if (typeof data.result === 'object' && data.result) {
        const result = {
          ...(data.result as unknown as NonNullable<AppSnapshot['latest_benchmark']>),
        };
        next.latest_benchmark = result;
        if (
          result.workload_version.startsWith('localsr-benchmark-v3') ||
          result.workload_version.startsWith('localsr-benchmark-v4')
        ) {
          if (result.workload_version.startsWith('localsr-benchmark-v3'))
            result.device_history = result.device_results ?? [];
          next.runtime.status_detail =
            result.recommended_device_name && result.recommended_device_seconds_per_input_mp != null
              ? benchmarkRecommendation(
                  result.recommended_device_name,
                  result.recommended_device_seconds_per_input_mp,
                )
              : translate('worker.benchmark.noDevicePassed');
          next.runtime.elapsed_seconds =
            result.result_elapsed_seconds ?? result.total_elapsed_seconds;
          next.runtime.throughput = result.recommended_device_seconds_per_input_mp ?? 0;
          next.runtime.throughput_unit = 's / input MP';
          next.runtime.thermal_status = result.thermal_state ?? next.runtime.thermal_status;
        } else if (result?.workload_version.startsWith('localsr-benchmark-v2')) {
          const old = snapshot.latest_benchmark;
          const history =
            old?.workload_version === result.workload_version
              ? old.device_history?.length
                ? old.device_history
                : (old.device_results ?? [])
              : [];
          const current = result.device_results ?? [];
          result.device_history = [
            ...history.filter((device) => !current.some((item) => item.device === device.device)),
            ...current,
          ];
          next.runtime.status_detail =
            result.cv_percent == null
              ? translate('worker.benchmark.tooFewReps')
              : result.stable
                ? result.system_score != null
                  ? translate('worker.benchmark.gpuScore', {
                      score: benchmarkNumber(result.system_score, 2),
                      cv: benchmarkNumber(result.cv_percent ?? 0, 1),
                    })
                  : translate('worker.benchmark.cpuScore', {
                      score: benchmarkNumber(result.cpu_score ?? 0, 2),
                      cv: benchmarkNumber(result.cv_percent ?? 0, 1),
                    })
                : translate('worker.benchmark.unstable', {
                    cv: benchmarkNumber(result.cv_percent ?? 0, 1),
                  });
          next.runtime.elapsed_seconds =
            result.result_elapsed_seconds ?? result.total_elapsed_seconds;
          next.runtime.throughput = result.system_score ?? result.cpu_score ?? 0;
          next.runtime.throughput_unit = 'output MP/s';
          next.runtime.thermal_status = result.thermal_state ?? next.runtime.thermal_status;
        } else {
          next.runtime.status_detail = translate('worker.benchmark.scoreLegacy', {
            score: result ? benchmarkNumber(result.score, 2) : '—',
          });
        }
      }
      break;
    case 'benchmark_cancelled':
      next.runtime.active_job_id = '';
      next.runtime.progress = 0;
      next.runtime.status_title = translate('statusBar.status.benchmarkCancelled');
      next.runtime.status_detail = translate('worker.benchmark.cancelledDetail');
      break;
    case 'benchmark_failed':
      next.runtime.active_job_id = '';
      next.runtime.progress = 0;
      next.runtime.status_title = translate('statusBar.status.benchmarkFailed');
      next.runtime.status_detail = workerEventError(data, 'errors.worker.benchmarkFailed');
      break;
    case 'result_picture_ready': {
      if (!eventJobId || eventJobId !== next.runtime.active_job_id) return snapshot;
      upsertSaving(next.runtime, eventJobId, {
        width: Number(data.width ?? 0),
        height: Number(data.height ?? 0),
      });
      break;
    }
    case 'preview_ready': {
      if (!eventJobId) return snapshot;
      const updated = updateSavingPreview(next.runtime, eventJobId, {
        width: Number(data.width ?? 0),
        height: Number(data.height ?? 0),
        preview_url: previewUrlFromData(data),
        preview_width: Number(data.preview_width ?? 0),
        preview_height: Number(data.preview_height ?? 0),
      });
      if (!updated) return snapshot;
      break;
    }
    case 'preview_failed': {
      if (!eventJobId) return snapshot;
      const updated = updateSavingPreview(next.runtime, eventJobId, {
        preview_url: '',
        preview_width: 0,
        preview_height: 0,
      });
      if (!updated) return snapshot;
      break;
    }
    case 'job_completed':
    case 'video_job_completed': {
      const completedId = eventJobId || snapshot.runtime.active_job_id;
      const endedSaving = removeSaving(next.runtime, completedId);
      const updatedJobs = setJobStatus(next.jobs, completedId, 'completed');
      if (updatedJobs) next.jobs = updatedJobs;
      next.runtime.active_job_id = '';
      next.runtime.frames_processed = 0;
      next.runtime.total_frames = 0;
      next.runtime.tiles_completed = 0;
      next.runtime.tiles_total = 0;
      next.runtime.main_model = '';
      next.runtime.can_keep_partial = undefined;
      next.runtime.hardware_note = '';
      next.runtime.job_steps = [];
      // Carry the saving picture across job_completed (for complete non-partial photos) so
      // there is no blank flash before the saved file's preview replaces it; otherwise drop
      // live thumbnails so video frames never act as a completed split result.
      next.runtime.result_preview_data_url =
        envelope.type === 'job_completed' && !data.partial && endedSaving?.preview_url
          ? endedSaving.preview_url
          : '';
      next.runtime.progress = 100;
      if (data.partial) {
        next.runtime.status_title = translate('statusBar.status.stoppedKept', {
          part: keptPart(next, envelope) || translate('worker.detail.theFinishedPart'),
        });
      } else {
        next.runtime.status_title = translate('statusBar.status.complete');
      }
      next.runtime.status_detail = backendDetail(
        String(data.notes || translate('statusBar.status.saved')),
      );
      next.runtime.last_output_path = String(data.output_path ?? '');
      next.runtime.elapsed_seconds = Math.max(
        Number(data.inference_seconds ?? 0),
        Number(data.elapsed_seconds ?? 0),
      );
      next.runtime.estimated_remaining_seconds = 0;
      break;
    }
    case 'job_cancelled': {
      const cancelledId = eventJobId || snapshot.runtime.active_job_id;
      removeSaving(next.runtime, cancelledId);
      const updatedJobs = setJobStatus(next.jobs, cancelledId, 'cancelled');
      if (updatedJobs) next.jobs = updatedJobs;
      next.runtime.active_job_id = '';
      next.runtime.frames_processed = 0;
      next.runtime.total_frames = 0;
      next.runtime.tiles_completed = 0;
      next.runtime.tiles_total = 0;
      next.runtime.main_model = '';
      next.runtime.can_keep_partial = undefined;
      next.runtime.hardware_note = '';
      next.runtime.job_steps = [];
      next.runtime.last_steps = null;
      next.runtime.result_preview_data_url = '';
      next.runtime.status_title = translate('queue.row.cancelled');
      next.runtime.status_detail = translate('worker.detail.cancelledCleanup');
      break;
    }
    case 'job_failed': {
      const failedId = eventJobId || snapshot.runtime.active_job_id;
      removeSaving(next.runtime, failedId);
      const updatedJobs = setJobStatus(next.jobs, failedId, 'failed');
      if (updatedJobs) next.jobs = updatedJobs;
      next.runtime.active_job_id = '';
      next.runtime.frames_processed = 0;
      next.runtime.total_frames = 0;
      next.runtime.tiles_completed = 0;
      next.runtime.tiles_total = 0;
      next.runtime.main_model = '';
      next.runtime.can_keep_partial = undefined;
      next.runtime.hardware_note = '';
      next.runtime.job_steps = [];
      next.runtime.last_steps = null;
      next.runtime.result_preview_data_url = '';
      next.runtime.status_title = translate('statusBar.status.couldNotFinish');
      next.runtime.status_detail = workerEventError(data, 'errors.worker.unknown');
      break;
    }
    case 'npu_preparing': {
      if (String(data.job_id ?? '') !== next.runtime.active_job_id) break;
      const modelId = String(data.model_id ?? '');
      const modelName = modelId ? modelDisplayName(next, modelId) : activeJobModelName(next);
      next.runtime.status_detail = translate('worker.detail.preparingNpu', { model: modelName });
      next.runtime.estimated_remaining_seconds = 0;
      next.runtime.hardware_note = '';
      break;
    }
    case 'engine_status': {
      if (!next.runtime.active_job_id || String(data.job_id ?? '') !== next.runtime.active_job_id) {
        break;
      }
      if (data.saving === true) {
        upsertSaving(next.runtime, String(data.job_id ?? ''));
      }
      const formatted = formatEngineStatus(String(data.message ?? ''), next);
      if (formatted === null) break;
      next.runtime.status_detail = formatted;
      if (isNpuPreparingText(formatted)) {
        next.runtime.estimated_remaining_seconds = 0;
      }
      // The next progress tick replaces the detail line; the route note (a check, a GPU
      // slower than the CPU, part of a model on the CPU) stays until the job ends.
      if (data.saving !== true) {
        next.runtime.hardware_note = next.runtime.status_detail;
      }
      break;
    }
    case 'warning':
      next.runtime.status_title = translate('statusBar.status.warning');
      next.runtime.status_detail = backendDetail(
        String(data.message ?? translate('worker.detail.warningFallback')),
      );
      break;
    case 'protocol_error':
      next.runtime.worker = 'failed';
      next.runtime.status_title = translate('statusBar.status.engineIncompatible');
      next.runtime.status_detail = backendDetail(
        String(data.message ?? translate('worker.detail.protocolMismatch')),
      );
      break;
    case 'download-queued': {
      const modelId = String(data.model_id ?? '');
      if (!modelId) break;
      const totalBytes = Number(data.total_bytes ?? 0);
      const current = ensureDownloads(next.runtime).filter((item) => item.model_id !== modelId);
      current.push({
        model_id: modelId,
        status: 'queued',
        progress: 0,
        downloaded_bytes: 0,
        total_bytes: Number.isFinite(totalBytes) ? totalBytes : 0,
      });
      syncPrimaryDownload(next.runtime, current);
      break;
    }
    case 'download-started': {
      const modelId = String(data.model_id ?? '');
      if (!modelId) break;
      const totalBytes = Number(data.total_bytes ?? 0);
      const existing = ensureDownloads(next.runtime);
      const index = existing.findIndex((item) => item.model_id === modelId);
      const entry: ModelDownloadStatus = {
        model_id: modelId,
        status: 'downloading',
        progress: 0,
        downloaded_bytes: 0,
        total_bytes:
          Number.isFinite(totalBytes) && totalBytes > 0
            ? totalBytes
            : (existing[index]?.total_bytes ?? 0),
        received_bytes: 0,
      };
      const updated =
        index >= 0 ? existing.map((item, i) => (i === index ? entry : item)) : [...existing, entry];
      syncPrimaryDownload(next.runtime, updated);
      break;
    }
    case 'download-progress': {
      const modelId = String(data.model_id ?? '');
      if (!modelId) break;
      const progress = clampPercent(Number(data.progress ?? 0));
      const downloadedBytes = Number(data.downloaded_bytes ?? 0);
      const totalBytes = Number(data.total_bytes ?? 0);
      const existing = ensureDownloads(next.runtime);
      const index = existing.findIndex((item) => item.model_id === modelId);
      const entry: ModelDownloadStatus = {
        model_id: modelId,
        status: 'downloading',
        progress,
        downloaded_bytes: Number.isFinite(downloadedBytes) ? downloadedBytes : 0,
        total_bytes:
          Number.isFinite(totalBytes) && totalBytes > 0
            ? totalBytes
            : (existing[index]?.total_bytes ?? 0),
      };
      if (
        data.phase === 'downloading' ||
        data.phase === 'verifying' ||
        data.phase === 'preparing' ||
        data.phase === 'waiting_for_connection'
      ) {
        entry.phase = data.phase;
      }
      if (data.received_bytes !== undefined) {
        const receivedBytes = Number(data.received_bytes);
        if (Number.isFinite(receivedBytes)) entry.received_bytes = receivedBytes;
      }
      const updated =
        index >= 0 ? existing.map((item, i) => (i === index ? entry : item)) : [...existing, entry];
      syncPrimaryDownload(next.runtime, updated);
      break;
    }
    case 'download-completed':
    case 'download-cancelled':
    case 'download-failed': {
      const modelId = String(data.model_id ?? '');
      const remaining = modelId
        ? ensureDownloads(next.runtime).filter((item) => item.model_id !== modelId)
        : [];
      syncPrimaryDownload(next.runtime, remaining);
      break;
    }
    case 'model_prepare_progress': {
      if (!data.install_prepare) break;
      const modelId = String(data.model_id ?? '');
      if (!modelId) break;
      const phase = String(data.phase ?? '');
      const existing = ensureDownloads(next.runtime);
      if (phase === 'preparing') {
        const progress = clampPercent(Number(data.progress ?? 0));
        const index = existing.findIndex((item) => item.model_id === modelId);
        const entry: ModelDownloadStatus = {
          model_id: modelId,
          status: 'downloading',
          progress,
          downloaded_bytes: existing[index]?.downloaded_bytes ?? 0,
          total_bytes: existing[index]?.total_bytes ?? 0,
          phase: 'preparing',
        };
        const updated =
          index >= 0
            ? existing.map((item, i) => (i === index ? entry : item))
            : [...existing, entry];
        syncPrimaryDownload(next.runtime, updated);
      } else {
        const remaining = existing.filter(
          (item) => !(item.model_id === modelId && item.phase === 'preparing'),
        );
        syncPrimaryDownload(next.runtime, remaining);
      }
      break;
    }
    default:
      return snapshot;
  }
  // A bar is drawn from these as a percentage of its track.
  next.runtime.progress = clampPercent(next.runtime.progress);
  next.runtime.download_progress = clampPercent(next.runtime.download_progress);
  return next;
}

function ensureDownloads(runtime: RuntimeStatus): ModelDownloadStatus[] {
  if (runtime.downloads) return runtime.downloads;
  return runtime.download_model_id
    ? [
        {
          model_id: runtime.download_model_id,
          status: 'downloading',
          progress: clampPercent(runtime.download_progress),
        },
      ]
    : [];
}

function syncPrimaryDownload(runtime: RuntimeStatus, list: ModelDownloadStatus[]): void {
  runtime.downloads = list;
  const primary = list.find((item) => item.status === 'downloading') ?? list[0];
  runtime.download_model_id = primary?.model_id ?? '';
  runtime.download_progress = primary ? clampPercent(primary.progress) : 0;
}

function clampPercent(value: number): number {
  return Number.isFinite(value) ? Math.min(100, Math.max(0, value)) : 0;
}
