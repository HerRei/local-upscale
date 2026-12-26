import { expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import type { PlanState } from './jobPlanClient';
import * as reasons from './startReasons';
import type { JobRecord, MediaItem, RuntimeStatus } from './types';

const base = demoSnapshot();
const photo = { name: 'photo.png', probe_status: 'ready', error: '' } as const;
const pending = { ...photo, probe_status: 'pending' } as const;
const unreadable = { ...photo, probe_status: 'failed', error: 'File damaged.' } as const;
const runtime = (patch: Partial<RuntimeStatus> = {}) => ({
  ...base,
  runtime: {
    ...base.runtime,
    worker: 'ready' as const,
    active_job_id: '',
    status_title: 'Ready',
    status_detail: '',
    ...patch,
  },
});
const media = (count: number): MediaItem[] =>
  Array.from({ length: count }, (_, index) => ({
    ...photo,
    id: String(index),
    kind: 'image',
    path: '/photo.png',
    width: 200,
    height: 100,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    selected: index === 0,
  }));

const ready: PlanState = { status: 'ready', stages: [] };
const loading: PlanState = { status: 'loading', stages: [], first: true };
const error: PlanState = { status: 'error', stages: [], message: 'Error' };

const preview = 'Preparing preview… Wait for “photo.png” before starting.';
const failedPreview = '“photo.png” cannot be processed: File damaged.';
const downloadWait = 'Wait for the download to finish.';
const planError = 'Could not work out the plan. Try again.';
const busyOne = 'The compatible item is already running or queued.';
const busyTwo = 'All 2 compatible items are already running or queued.';
const mismatch = '“photo.png” does not match video; select a compatible item.';
const selectItem = 'Select a compatible item before starting.';
const nothing = 'Nothing to run.';
const size = 'Output is too large.';
const skipped = "1 file can't be read and is skipped.";
const incompatible =
  '1 image item can be queued with this setup; select the other media type to configure it separately.';

function cases<Input extends object, Output>(
  name: string,
  derive: (input: Input) => Output,
  defaults: NoInfer<Input>,
  rows: [string, Partial<NoInfer<Input>>, NoInfer<Output>][],
) {
  it.each(rows)(name + ': %s', (_label, input, expected) => {
    expect(derive({ ...defaults, ...input })).toEqual(expected);
  });
}

const failureJob: JobRecord = {
  id: 'failed',
  media_id: 'photo',
  media_name: photo.name,
  media_kind: 'image',
  status: 'failed',
  progress: 0,
  output_path: '',
  error: 'GPU driver reset.',
  created_at: 0,
};
cases(
  'job ID for retry',
  reasons.failedJobIdForRetry,
  {
    lastFailureJobId: '',
    snapshot: { jobs: [{ ...failureJob, id: 'done', status: 'completed' }, failureJob] },
  },
  [
    ['prefers the remembered ID', { lastFailureJobId: 'remembered' }, 'remembered'],
    ['finds the first failed job', {}, 'failed'],
    ['has no failed job', { snapshot: { jobs: [] } }, ''],
  ],
);

cases(
  'accelerator failure',
  reasons.acceleratorFailure,
  {
    settings: { task: 'upscale', device_id: 'gpu' },
    failedJobIdForRetry: 'failed',
    lastFailureRaw: 'GPU driver reset.',
  },
  [
    ['recognizes a GPU failure', {}, true],
    ['recognizes an NPU failure', { lastFailureRaw: 'NPU rejected a check.' }, true],
    ['recognizes a driver failure', { lastFailureRaw: 'The graphics driver reset.' }, true],
    ['excludes CPU runs', { settings: { task: 'upscale', device_id: 'cpu' } }, false],
    ['excludes edit jobs', { settings: { task: 'edit', device_id: 'gpu' } }, false],
    ['requires a retryable job', { failedJobIdForRetry: '' }, false],
    ['requires a word boundary', { lastFailureRaw: 'GPU0 is idle.' }, false],
  ],
);

cases(
  'safe memory fix offered (G-8)',
  reasons.safeMemoryFixOffered,
  {
    settings: { task: 'upscale', safe_memory: false },
    failedJobIdForRetry: 'failed',
    lastFailureRaw: 'CUDA out of memory.',
  },
  [
    ['offers on OOM upscale when safe memory is off', {}, true],
    [
      'offers on memory_at_start error code',
      { lastFailureRaw: '', failedJob: { error_code: 'memory_at_start' } },
      true,
    ],
    [
      'omits when safe memory is already on',
      { settings: { task: 'upscale', safe_memory: true } },
      false,
    ],
    ['omits for edit jobs', { settings: { task: 'edit', safe_memory: false } }, false],
    ['omits for non-memory failures', { lastFailureRaw: 'Folder is read-only.' }, false],
  ],
);

cases(
  'upscale at 2× fix offered (G-8)',
  reasons.upscaleAt2xFixOffered,
  {
    settings: { task: 'upscale', output_scale: 4 },
    selectedMedia: { kind: 'image' },
    failedJobIdForRetry: 'failed',
    lastFailureRaw: 'Out of memory while upscaling.',
  },
  [
    ['offers on 4× photo OOM', {}, true],
    [
      'offers on WebP 16383 size limit failure',
      { lastFailureRaw: 'Exceeds 16383 pixel limit' },
      true,
    ],
    ['omits when already at 2×', { settings: { task: 'upscale', output_scale: 2 } }, false],
    ['omits for video', { selectedMedia: { kind: 'video' } }, false],
    ['omits for restore task', { settings: { task: 'denoise', output_scale: 4 } }, false],
  ],
);

cases('formatted hardware note', reasons.formattedHardwareNote, { snapshot: runtime() }, [
  ['omits notes when idle', { snapshot: runtime({ hardware_note: 'The GPU slowed down.' }) }, ''],
  [
    'omits the note without a route message',
    { snapshot: runtime({ active_job_id: 'job', hardware_note: '' }) },
    '',
  ],
  [
    'suppresses plain route confirmations',
    { snapshot: runtime({ active_job_id: 'job', hardware_note: 'Model runs on the GPU.' }) },
    '',
  ],
  [
    'formats the route note for an active job',
    { snapshot: runtime({ active_job_id: 'job', hardware_note: '  The GPU slowed down.  ' }) },
    'The GPU slowed down.',
  ],
]);

cases(
  'hardware note',
  reasons.hardwareNote,
  { snapshot: runtime(), formattedHardwareNote: 'GPU slowed down.' },
  [
    ['keeps its own line', {}, 'GPU slowed down.'],
    [
      'deduplicates the runtime detail',
      { snapshot: runtime({ status_detail: 'GPU slowed down.' }) },
      '',
    ],
    ['omits a missing note', { formattedHardwareNote: '' }, ''],
  ],
);

cases(
  'CUDA unavailable reason',
  reasons.cudaUnavailableReason,
  { snapshot: { engines: undefined } },
  [
    ['has no engine information', {}, undefined],
    [
      'reads the engine recommendation',
      {
        snapshot: {
          engines: { recommendation: { cuda_unavailable_reason: 'CUDA is unavailable.' } },
        },
      },
      'CUDA is unavailable.',
    ],
  ],
);

const gpuSuggestion = { name: 'AMD Radeon', download: 'ROCm' } as const;
const cuda = 'CUDA is unavailable.';
const gtx850mReason =
  "Your NVIDIA GeForce GTX 850M is below compute capability 7.5, which LocalSR's CUDA engine needs (Turing, including the RTX 20 series, or newer). Use the DirectML engine on this computer.";
const oldDriverReason =
  "Your NVIDIA driver (550.54) is older than 580, which LocalSR's CUDA engine needs for your NVIDIA GeForce RTX 3060. Update your NVIDIA driver, or use the DirectML engine on this computer.";
const runtimeWithEngine = (backend: string, patch: Partial<RuntimeStatus> = {}) => ({
  ...runtime(patch),
  engines: {
    ...base.engines!,
    active_backend: backend,
    installed: [
      {
        id: `engine-${backend}`,
        backend,
        bundled: true,
        active: true,
        path: '',
      },
    ],
  },
});
const cpuSnapshot = {
  ...runtime(),
  capabilities: { ...base.capabilities, gpu_suggestion: gpuSuggestion },
};

cases(
  'hardware hint',
  reasons.hardwareHint,
  {
    snapshot: runtime(),
    activeDownload: '',
    preparing: false,
    booting: false,
    lastFailure: '',
    downloadFailureLine: null,
    cudaUnavailableReason: undefined,
    engineOffer: null,
    settings: { task: 'upscale', device_id: 'gpu' },
    platform: 'linux',
  },
  [
    ['omits a hint on an accelerator', {}, null],
    [
      'waits until the worker is ready',
      { snapshot: runtime({ worker: 'starting' }), cudaUnavailableReason: cuda },
      null,
    ],
    [
      'omits the hint during a job',
      { snapshot: runtime({ active_job_id: 'job' }), cudaUnavailableReason: cuda },
      null,
    ],
    [
      'omits the hint during a download',
      { activeDownload: 'model', cudaUnavailableReason: cuda },
      null,
    ],
    ['omits the hint during preparation', { preparing: true, cudaUnavailableReason: cuda }, null],
    ['omits the hint during boot', { booting: true, cudaUnavailableReason: cuda }, null],
    [
      'omits the hint when a run failed',
      { lastFailure: 'Failure.', cudaUnavailableReason: cuda },
      null,
    ],
    [
      'omits the hint when a download failed',
      { downloadFailureLine: { title: 'Failure' }, cudaUnavailableReason: cuda },
      null,
    ],
    [
      'omits the hint on a warning',
      { snapshot: runtime({ status_title: 'Warning' }), cudaUnavailableReason: cuda },
      null,
    ],
    [
      'shows the CUDA reason when the CUDA engine is active and there is no download notice',
      { snapshot: runtimeWithEngine('cuda'), cudaUnavailableReason: cuda },
      { text: cuda, downloads: false },
    ],
    [
      'shows the CUDA reason when an installed CUDA engine is active even if active_backend is empty',
      {
        snapshot: {
          ...runtimeWithEngine('cuda'),
          engines: { ...runtimeWithEngine('cuda').engines, active_backend: '' },
        },
        cudaUnavailableReason: gtx850mReason,
      },
      { text: gtx850mReason, downloads: false },
    ],
    [
      'shows the old-driver CUDA reason when the CUDA engine is active',
      { snapshot: runtimeWithEngine('cuda'), cudaUnavailableReason: oldDriverReason },
      { text: oldDriverReason, downloads: false },
    ],
    [
      'omits the CUDA reason when the DirectML engine is already active',
      { snapshot: runtimeWithEngine('directml'), cudaUnavailableReason: gtx850mReason },
      null,
    ],
    [
      'omits the old-driver CUDA reason when the DirectML engine is already active',
      { snapshot: runtimeWithEngine('directml'), cudaUnavailableReason: oldDriverReason },
      null,
    ],
    [
      'omits the CUDA reason when the CPU engine is active',
      { snapshot: runtimeWithEngine('cpu'), cudaUnavailableReason: gtx850mReason },
      null,
    ],
    [
      'omits the CUDA reason when the ROCm engine is active',
      { snapshot: runtimeWithEngine('rocm'), cudaUnavailableReason: gtx850mReason },
      null,
    ],
    [
      'uses the existing engine offer instead of adding a CUDA hint',
      {
        snapshot: runtimeWithEngine('cuda'),
        cudaUnavailableReason: cuda,
        engineOffer: { backend: 'cuda' },
      },
      null,
    ],
    [
      'uses the existing GPU notice instead of adding a CUDA hint',
      {
        cudaUnavailableReason: cuda,
        snapshot: { ...runtimeWithEngine('cuda'), gpu_download_notice: 'Offer' },
      },
      null,
    ],
    [
      'explains a CPU-only route for an upscale task',
      { settings: { task: 'upscale', device_id: 'cpu' }, snapshot: cpuSnapshot },
      {
        text: 'Runs on the CPU. This computer has AMD Radeon, which the ROCm download of LocalSR can use.',
        downloads: true,
      },
    ],
    [
      'has no CPU advice without hardware suggestions',
      { settings: { task: 'upscale', device_id: 'cpu' } },
      null,
    ],
    [
      'requires a chosen task for CPU advice',
      { settings: { task: '', device_id: 'cpu' }, snapshot: cpuSnapshot },
      null,
    ],
    [
      'omits CPU advice for edit',
      { settings: { task: 'edit', device_id: 'cpu' }, snapshot: cpuSnapshot },
      null,
    ],
  ],
);

const readyItems = media(2);
const pendingItem = { ...readyItems[0], ...pending };
const unreadableItem = { ...readyItems[1], ...unreadable };

cases('first unready medium', reasons.unreadyMedia, { media: readyItems }, [
  ['has only ready items', {}, undefined],
  [
    'returns the first matched item',
    { media: [readyItems[0], pendingItem, unreadableItem] },
    pendingItem,
  ],
  ['includes probe failures', { media: [unreadableItem, pendingItem] }, unreadableItem],
  ['has no items', { media: [] }, undefined],
]);

cases('preparing note', reasons.preparingNote, { media: pending }, [
  ['asks to wait for a pending probe', {}, preview],
  ['reports a failed probe', { media: unreadable }, failedPreview],
  // GUI round 2, #26: a coded failure uses the viewer's plain sentence, not the raw error.
  [
    'a coded probe failure uses the plain sentence (video as image)',
    {
      media: {
        ...unreadable,
        error: 'Could not decode TIFF header.',
        probe_error_code: 'video_as_image',
      },
    },
    "photo.png is a video with a picture's ending. Rename it to .mp4 or .mov and add it again.",
  ],
  [
    'a coded probe failure uses the plain sentence (no video)',
    { media: { ...unreadable, error: 'no streams', probe_error_code: 'no_video' } },
    'photo.png has no picture, only sound.',
  ],
  [
    'an unknown code keeps the name and the host error',
    { media: { ...unreadable, probe_error_code: 'something_new' } },
    failedPreview,
  ],
  [
    'a pending item with a stale code still asks to wait',
    { media: { ...pending, probe_error_code: 'video_as_image' } },
    preview,
  ],
]);

cases(
  'incompatible note',
  reasons.incompatibleNote,
  {
    settings: { task: 'upscale' },
    snapshot: { media: readyItems },
    taskMedia: media(1),
    queueableMedia: media(1),
  },
  [
    ['describes a single compatible image', {}, incompatible],
    [
      'uses video and the plural when appropriate',
      { settings: { task: 'video' }, queueableMedia: media(2) },
      '2 video items can be queued with this setup; select the other media type to configure it separately.',
    ],
    ['omits the note when all media match', { taskMedia: readyItems }, ''],
    ['omits the note when no task is chosen', { settings: { task: '' } }, ''],
  ],
);

cases(
  'scope hint',
  reasons.scopeHint,
  {
    unreadyMedia: undefined,
    settings: { task: 'video', batch_mode: true },
    queueableMedia: [],
    runnableMedia: media(1),
    incompatibleNote: incompatible,
    selectedMedia: photo,
    mediaMatchesTask: false,
  },
  [
    ['reports probe preparation before the batch hint', { unreadyMedia: pending }, preview],
    ['reports one busy compatible item', {}, busyOne],
    ['reports several busy compatible items', { runnableMedia: readyItems }, busyTwo],
    [
      'shows the incompatible note when a batch has a runnable item',
      { queueableMedia: media(1) },
      incompatible,
    ],
    ['shows the incompatible note when no item can run', { runnableMedia: [] }, incompatible],
    [
      'explains the selected-item mismatch',
      { settings: { task: 'video', batch_mode: false } },
      mismatch,
    ],
    [
      'omits a hint for a matching single selection',
      { settings: { task: 'video', batch_mode: false }, mediaMatchesTask: true },
      '',
    ],
  ],
);

cases(
  'mismatch note',
  reasons.mismatchNote,
  {
    selectedMedia: photo,
    mediaMatchesTask: false,
    settings: { task: 'video' },
  },
  [
    ['names the incompatible task', {}, mismatch],
    [
      'uses a generic task name when no task is set',
      { settings: { task: '' } },
      '“photo.png” does not match the chosen task; select a compatible item.',
    ],
    ['omits the note when the task matches', { mediaMatchesTask: true }, ''],
    ['omits the note without a selection', { selectedMedia: undefined }, ''],
  ],
);

cases(
  'single start hint',
  reasons.singleHint,
  {
    planState: ready,
    sizeProblemQueue: '',
    hasNothingToRun: false,
    nothingToRunReason: nothing,
    anyDownloadBlockingStart: false,
    snapshot: { media: readyItems },
    unreadyMedia: undefined,
    mismatchNote: '',
    queueableMedia: media(1),
    runnableMedia: readyItems,
    canStart: false,
    canPrepare: false,
    incompatibleNote: incompatible,
  },
  [
    [
      'prioritizes plan failure over output size',
      { planState: error, sizeProblemQueue: size },
      planError,
    ],
    [
      'prioritizes size over nothing to run',
      { sizeProblemQueue: size, hasNothingToRun: true },
      size,
    ],
    [
      'prioritizes nothing to run over downloads',
      { hasNothingToRun: true, anyDownloadBlockingStart: true },
      nothing,
    ],
    ['waits for an active download', { anyDownloadBlockingStart: true }, downloadWait],
    [
      'omits the hint with fewer than two inputs',
      { snapshot: { media: media(1) }, unreadyMedia: pending },
      '',
    ],
    ['explains the first unready item', { unreadyMedia: pending, mismatchNote: mismatch }, preview],
    [
      'prefers the mismatch note over queue occupancy',
      { mismatchNote: mismatch, queueableMedia: [] },
      mismatch,
    ],
    ['explains the occupied queue', { queueableMedia: [] }, busyTwo],
    ['shows the incompatible note when Start is available', { canStart: true }, incompatible],
    [
      'shows the incompatible note when downloads can be prepared',
      { canPrepare: true },
      incompatible,
    ],
    ['omits a hint when Start is unavailable', {}, ''],
  ],
);

const titleDefaults = {
  planState: ready,
  anyDownloadBlockingStart: false,
  nothingToRunReason: nothing,
};
cases(
  'selected-item start title',
  reasons.oneTitle,
  {
    ...titleDefaults,
    sizeProblemOne: '',
    oneUnready: undefined,
    hasNothingToRun: false,
    mismatchNote: '',
    canPrepareOne: false,
    downloads: { bytes: 2_000_000 },
  },
  [
    [
      'prioritizes plan failure over downloads',
      { planState: error, anyDownloadBlockingStart: true },
      planError,
    ],
    [
      'prioritizes downloads over size',
      { anyDownloadBlockingStart: true, sizeProblemOne: size },
      downloadWait,
    ],
    ['prioritizes size over preview', { sizeProblemOne: size, oneUnready: pending }, size],
    [
      'prioritizes preview over nothing to run',
      { oneUnready: pending, hasNothingToRun: true },
      preview,
    ],
    ['explains nothing to run', { hasNothingToRun: true }, nothing],
    [
      'prefers the mismatch note over a download estimate',
      { mismatchNote: mismatch, canPrepareOne: true },
      mismatch,
    ],
    ['shows required download size', { canPrepareOne: true }, 'Downloads 2 MB first.'],
    ['has no title with nothing to explain', {}, ''],
  ],
);

cases(
  'skipped unreadable note',
  reasons.skippedUnreadableNote,
  {
    snapshot: { ...runtime(), media: readyItems },
    unreadableTaskMedia: [unreadableItem],
    queueableMedia: readyItems,
  },
  [
    ['reports one skipped file', {}, skipped],
    [
      'reports several skipped files',
      { unreadableTaskMedia: [unreadableItem, unreadableItem] },
      "2 files can't be read and are skipped.",
    ],
    [
      'omits the note during an active job',
      { snapshot: { ...runtime({ active_job_id: 'job' }), media: readyItems } },
      '',
    ],
    ['omits the note for a single input', { snapshot: { ...runtime(), media: media(1) } }, ''],
    ['omits the note when no unreadable files exist', { unreadableTaskMedia: [] }, ''],
    ['omits the note when no files can be queued', { queueableMedia: [] }, ''],
  ],
);

cases('readable task media', reasons.hasReadableTaskMedia, { taskMedia: readyItems }, [
  ['has ready items', {}, true],
  ['also counts a pending probe', { taskMedia: [pendingItem, unreadableItem] }, true],
  ['has only failed probes', { taskMedia: [unreadableItem] }, false],
  ['has no items', { taskMedia: [] }, false],
]);

cases(
  'all-items start title',
  reasons.allTitle,
  {
    ...titleDefaults,
    sizeProblemAll: '',
    allUnready: undefined,
    queueHasNothingToRun: false,
    hasReadableTaskMedia: true,
    queueableMedia: readyItems,
    unreadableTaskMedia: [],
    canStartAll: false,
    canPrepareAll: false,
    skippedUnreadableNote: '',
    incompatibleNote: '',
    settings: { task: 'upscale', edit_seed: 17 },
    runnableMedia: readyItems,
  },
  [
    [
      'prioritizes plan failure over downloads',
      { planState: error, anyDownloadBlockingStart: true },
      planError,
    ],
    [
      'prioritizes downloads over size',
      { anyDownloadBlockingStart: true, sizeProblemAll: size },
      downloadWait,
    ],
    ['prioritizes size over preview', { sizeProblemAll: size, allUnready: pending }, size],
    [
      'prioritizes preview over nothing to run',
      { allUnready: pending, queueHasNothingToRun: true },
      preview,
    ],
    [
      'prefers nothing to run when readable items exist',
      { queueHasNothingToRun: true, queueableMedia: [], unreadableTaskMedia: [unreadableItem] },
      nothing,
    ],
    [
      'reports the first unreadable file when no item can start',
      {
        queueableMedia: [],
        unreadableTaskMedia: [unreadableItem],
        hasReadableTaskMedia: false,
        queueHasNothingToRun: true,
      },
      failedPreview,
    ],
    [
      'reports nothing to run when no unreadable files exist',
      { queueHasNothingToRun: true, hasReadableTaskMedia: false },
      nothing,
    ],
    [
      'prioritizes skipped files over incompatible files',
      { canStartAll: true, skippedUnreadableNote: skipped, incompatibleNote: incompatible },
      skipped,
    ],
    [
      'prioritizes incompatible files over batch edit copy',
      {
        canPrepareAll: true,
        incompatibleNote: incompatible,
        settings: { task: 'edit', edit_seed: 17 },
      },
      incompatible,
    ],
    [
      'explains batch edit and the shared seed',
      { canStartAll: true, settings: { task: 'edit', edit_seed: 17 } },
      'Edits 2 photos one after another, each with this instruction and seed 17.',
    ],
    [
      'adds painted photo count to batch edit title when some photos have edit paint',
      { canStartAll: true, settings: { task: 'edit', edit_seed: 17 }, editPaintedCount: 1 },
      'Edits 2 photos one after another, each with this instruction and seed 17. 1 of them has a painted area and changes only there.',
    ],
    ['omits the title for an ordinary ready batch', { canStartAll: true }, ''],
    ['explains an already occupied queue', { queueableMedia: [] }, busyTwo],
    ['has no title when there is nothing to explain', {}, ''],
  ],
);

cases(
  'all-items start phrase',
  reasons.allPhrase,
  { startVerb: 'upscale', queueableMedia: readyItems, settings: { task: 'upscale' } },
  [
    ['uses the number of images', {}, 'upscale all 2'],
    [
      'uses upscale for video with one clip',
      { startVerb: 'upscale', queueableMedia: media(1), settings: { task: 'video' } },
      'upscale 1 file',
    ],
    [
      'uses upscale for video with several clips',
      { startVerb: 'upscale', settings: { task: 'video' } },
      'upscale all 2',
    ],
  ],
);

cases('settings lock reason', reasons.lockReason, { cancelling: false }, [
  ['explains an active run', {}, 'Finish or cancel the run to change settings.'],
  [
    'explains cleanup during cancellation',
    { cancelling: true },
    'Stopping your queue… Controls unlock when processing has stopped and temporary output is removed.',
  ],
]);

cases(
  'head block reason',
  reasons.headBlockReason,
  {
    snapshot: runtime(),
    movingModels: false,
    anyDownloadBlockingStart: false,
    planState: ready,
    settings: { task: 'upscale' },
  },
  [
    [
      'prioritizes an active job over moving models',
      { snapshot: runtime({ active_job_id: 'job' }), movingModels: true },
      'Wait for the current job to finish.',
    ],
    [
      'prioritizes moving models over downloads',
      { movingModels: true, anyDownloadBlockingStart: true },
      'Wait for models to finish moving.',
    ],
    [
      'prioritizes downloads over a plan error',
      { anyDownloadBlockingStart: true, planState: error },
      downloadWait,
    ],
    [
      'prioritizes a plan error over a worker failure',
      { planState: error, snapshot: runtime({ worker: 'failed' }) },
      planError,
    ],
    ['waits for the first plan', { planState: loading }, 'Working out the plan…'],
    ['allows a later plan refresh', { planState: { ...loading, first: false } }, ''],
    [
      'trims the failed worker’s reason',
      { snapshot: runtime({ worker: 'failed', status_detail: ' Failed to load. ' }) },
      'Failed to load.',
    ],
    [
      'uses the fallback for an unavailable worker',
      { snapshot: runtime({ worker: 'unavailable', status_detail: ' ' }) },
      'The processing engine could not start.',
    ],
    [
      'allows starting while the worker is silently starting',
      { snapshot: runtime({ worker: 'starting' }) },
      '',
    ],
    [
      'asks for a task when none was chosen',
      { settings: { task: '' } },
      'Choose a task before starting.',
    ],
    ['has no reason when the worker and plan are ready', {}, ''],
  ],
);

const requiredModels = 'Choose or download the required models before starting.';
cases(
  'tail block reason',
  reasons.tailBlockReason,
  {
    editBlockReason: '',
    editReferenceReason: '',
    videoFormatBlockReason: '',
    settings: { task: 'upscale' },
    editInstructionReady: true,
    modelReady: true,
    fixesReady: true,
    interpolationReady: true,
    stepsReady: true,
  },
  [
    [
      'prioritizes the edit blocker',
      {
        editBlockReason: 'Edit',
        editReferenceReason: 'Reference',
        videoFormatBlockReason: 'Video',
      },
      'Edit',
    ],
    [
      'prioritizes the edit reference next',
      { editReferenceReason: 'Reference', videoFormatBlockReason: 'Video' },
      'Reference',
    ],
    ['reports the video format reason', { videoFormatBlockReason: 'Video' }, 'Video'],
    [
      'needs the edit instruction before a model check',
      { settings: { task: 'edit' }, editInstructionReady: false, modelReady: false },
      'Write what to change first.',
    ],
    ['needs the main model', { modelReady: false }, requiredModels],
    ['needs fix models', { fixesReady: false }, requiredModels],
    ['needs interpolation models', { interpolationReady: false }, requiredModels],
    ['needs step models', { stepsReady: false }, requiredModels],
    [
      'names why an installed model cannot run instead of asking for a download',
      { modelReady: false, modelReason: 'Recover needs a Mac with 16 GB of memory.' },
      'Recover needs a Mac with 16 GB of memory.',
    ],
    ['still asks for a download without a model reason', { modelReady: false }, requiredModels],
    [
      'names the HDR conflict',
      { hdrReason: 'Choose a HAT model for HDR preservation.' },
      'Choose a HAT model for HDR preservation.',
    ],
    [
      'names the missing Clean up audio model',
      { audioReady: false },
      'Download the Clean up audio model before starting.',
    ],
    ['reports the general starting blocker', {}, 'The current settings are not ready to start.'],
  ],
);

const blockDefaults = {
  headBlockReason: '',
  hasReadableTaskMedia: true,
  nothingToRunReason: nothing,
  unreadableTaskMedia: [],
  tailBlockReason: 'Tail',
};

cases(
  'selected scope block reason',
  reasons.startBlockReason,
  {
    ...blockDefaults,
    queueSelection: readyItems,
    hasNothingToRun: false,
    settings: { batch_mode: false },
    selectedMedia: photo,
    unreadyMedia: undefined,
    scopeHint: 'Scope',
    sizeProblemQueue: '',
  },
  [
    ['prioritizes the head reason', { headBlockReason: 'Head', queueSelection: [] }, 'Head'],
    [
      'reports nothing to run for an empty readable batch',
      {
        queueSelection: [],
        hasNothingToRun: true,
        settings: { batch_mode: true },
        unreadableTaskMedia: [unreadableItem],
      },
      nothing,
    ],
    [
      'shows a failed probe in an empty unreadable batch',
      {
        queueSelection: [],
        hasNothingToRun: true,
        settings: { batch_mode: true },
        hasReadableTaskMedia: false,
        unreadableTaskMedia: [unreadableItem],
      },
      failedPreview,
    ],
    [
      'reports nothing to run for a non-failed single selection',
      { queueSelection: [], hasNothingToRun: true },
      nothing,
    ],
    [
      'shows the failed probe for a failed selection',
      {
        queueSelection: [],
        hasNothingToRun: true,
        selectedMedia: unreadable,
        unreadableTaskMedia: [unreadableItem],
      },
      failedPreview,
    ],
    ['prompts for selection when the queue is empty', { queueSelection: [] }, selectItem],
    [
      'uses the scope hint while a probe is pending',
      { unreadyMedia: pending, sizeProblemQueue: size },
      'Scope',
    ],
    [
      'prioritizes a size problem over nothing to run',
      { sizeProblemQueue: size, hasNothingToRun: true },
      size,
    ],
    ['reports nothing to run after size checks', { hasNothingToRun: true }, nothing],
    ['uses the final fallback', {}, 'Tail'],
  ],
);

cases(
  'all-items block reason',
  reasons.allBlockReason,
  {
    ...blockDefaults,
    queueableMedia: readyItems,
    queueHasNothingToRun: false,
    allUnready: undefined,
    sizeProblemAll: '',
  },
  [
    ['prioritizes the head reason', { headBlockReason: 'Head', queueableMedia: [] }, 'Head'],
    [
      'reports nothing to run when readable items exist but no item is queueable',
      { queueableMedia: [], queueHasNothingToRun: true, unreadableTaskMedia: [unreadableItem] },
      nothing,
    ],
    [
      'reports the first failed probe when no file is readable',
      {
        queueableMedia: [],
        queueHasNothingToRun: true,
        hasReadableTaskMedia: false,
        unreadableTaskMedia: [unreadableItem],
      },
      failedPreview,
    ],
    [
      'reports nothing to run when no failed probe exists',
      { queueableMedia: [], queueHasNothingToRun: true, hasReadableTaskMedia: false },
      nothing,
    ],
    ['prompts for selection when the queue is empty', { queueableMedia: [] }, selectItem],
    [
      'reports a pending probe before a size problem',
      { allUnready: pending, sizeProblemAll: size },
      preview,
    ],
    [
      'prioritizes a size problem over nothing to run',
      { sizeProblemAll: size, queueHasNothingToRun: true },
      size,
    ],
    ['reports nothing to run after size checks', { queueHasNothingToRun: true }, nothing],
    ['uses the final fallback', {}, 'Tail'],
  ],
);

cases(
  'all-items blocked candidate',
  reasons.allBlockedCandidate,
  {
    scopeChoice: true,
    canStartAll: false,
    canPrepareAll: false,
    booting: false,
    activeDownload: '',
    preparing: false,
    downloadStatus: null,
    downloadFailureLine: null,
    allTitle: 'Title',
    allBlockReason: 'Reason',
  },
  [
    ['prefers the all-items title', {}, 'Title'],
    ['falls back to the block reason', { allTitle: '' }, 'Reason'],
    ['has no scope choice', { scopeChoice: false }, ''],
    ['can start all items', { canStartAll: true }, ''],
    ['can prepare all items', { canPrepareAll: true }, ''],
    ['is booting', { booting: true }, ''],
    ['has an active download', { activeDownload: 'model' }, ''],
    ['is preparing', { preparing: true }, ''],
    ['has download status', { downloadStatus: { title: 'Downloading' } }, ''],
    ['has a download failure', { downloadFailureLine: { title: 'Failure' } }, ''],
  ],
);

cases(
  'all-items blocked note',
  reasons.allBlockedNote,
  {
    allBlockedCandidate: size,
    idleSummary: '',
    effectiveStatusDetail: '',
    hasNothingToRun: false,
    nothingToRunReason: nothing,
  },
  [
    ['shows a distinct reason in the status bar', {}, size],
    ['has no candidate note', { allBlockedCandidate: '' }, ''],
    ['deduplicates text inside the idle summary', { idleSummary: 'Invalid size · ' + size }, ''],
    ['deduplicates exact status detail', { effectiveStatusDetail: size }, ''],
    [
      'keeps a note that only partially matches the status detail',
      { effectiveStatusDetail: 'Invalid size · ' + size },
      size,
    ],
    [
      'deduplicates the nothing-to-run reason when active',
      { allBlockedCandidate: nothing, hasNothingToRun: true },
      '',
    ],
    ['keeps the reason when nothing to run is inactive', { allBlockedCandidate: nothing }, nothing],
  ],
);

cases(
  'allPhrase singular vs plural (R5-12)',
  reasons.allPhrase,
  {
    startVerb: 'upscale',
    queueableMedia: [{ id: 'a' } as never],
    settings: { task: 'upscale' as const },
  },
  [
    ['uses singular file wording for 1 eligible upscale item', {}, 'upscale 1 file'],
    [
      'uses singular file wording for 1 eligible restore item',
      { startVerb: 'restore', settings: { task: 'denoise' as const } },
      'restore 1 file',
    ],
    [
      'uses singular file wording for 1 eligible edit item',
      { startVerb: 'edit', settings: { task: 'edit' as const } },
      'edit 1 file',
    ],
    [
      'uses all N wording for 2 eligible items',
      { queueableMedia: [{ id: 'a' } as never, { id: 'b' } as never] },
      'upscale all 2',
    ],
    [
      'subtracts skipped oversize items from the batch count (C3-06)',
      {
        queueableMedia: [{ id: 'a' } as never, { id: 'b' } as never, { id: 'c' } as never],
        skippedIds: new Set(['c']),
      },
      'upscale all 2',
    ],
    [
      'falls back to singular file wording when skipped items leave 1 runnable item (C3-06)',
      {
        queueableMedia: [{ id: 'a' } as never, { id: 'b' } as never],
        skippedIds: new Set(['b']),
      },
      'upscale 1 file',
    ],
    ['omits all 0 when zero upscale items can run (C3-06)', { queueableMedia: [] }, 'upscale'],
    [
      'omits all 0 when zero restore items can run (C3-06)',
      { queueableMedia: [], startVerb: 'restore', settings: { task: 'denoise' as const } },
      'restore',
    ],
    [
      'omits all 0 when all queued items are skipped (C3-06)',
      {
        queueableMedia: [{ id: 'a' } as never, { id: 'b' } as never],
        skippedIds: new Set(['a', 'b']),
      },
      'upscale',
    ],
  ],
);
