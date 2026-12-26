import { expect, it } from 'vitest';
import { demoSnapshot } from './demo';
import { translate } from './i18n';
import * as status from './statusText';
import type { JobRecord, RuntimeStatus } from './types';

const snapshot = demoSnapshot();
const photo = {
  id: 'photo',
  kind: 'image',
  probe_status: 'ready',
  error: '',
  width: 200,
  height: 100,
} as const;
const video = { id: 'video', kind: 'video' } as const;

function job(patch: Partial<JobRecord> = {}): JobRecord {
  return {
    id: 'job',
    media_id: photo.id,
    media_name: 'Photo',
    media_kind: 'image',
    status: 'completed',
    progress: 100,
    output_path: '/output.png',
    error: '',
    created_at: 1,
    ...patch,
  };
}

const runtime = (patch: Partial<RuntimeStatus> = {}) => ({
  ...snapshot,
  runtime: {
    ...snapshot.runtime,
    worker: 'ready' as const,
    active_job_id: '',
    status_title: 'Ready',
    status_detail: '',
    last_output_path: '',
    ...patch,
  },
});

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

it('matches image restore and upscale together and keeps edit and video separate', () => {
  expect(status.resultKindMatchesTask('restore', 'upscale')).toBe(true);
  expect(status.resultKindMatchesTask('upscale', 'denoise')).toBe(true);
  expect(status.resultKindMatchesTask('edit', 'edit')).toBe(true);
  expect(status.resultKindMatchesTask('video', 'video')).toBe(true);
  expect(status.resultKindMatchesTask('upscale', 'edit')).toBe(false);
  expect(status.resultKindMatchesTask('restore', 'video')).toBe(false);
  expect(status.resultKindMatchesTask('edit', 'upscale')).toBe(false);
  expect(status.resultKindMatchesTask(undefined, 'edit')).toBe(true);
  expect(status.resultKindMatchesTask('unknown', '')).toBe(true);
});

const first = job({ id: 'first' });
const newest = job({ id: 'newest', created_at: 2 });
const jobs = [
  first,
  newest,
  job({ id: 'tie', created_at: 2 }),
  job({ media_id: video.id, created_at: 3 }),
];

cases(
  'selected latest job',
  status.selectedLatestJob,
  { snapshot: { jobs }, selectedMedia: photo },
  [
    ['keeps the first matching job on a timestamp tie', {}, newest],
    ['has no selection', { selectedMedia: undefined }, undefined],
    ['has no matching job', { selectedMedia: { id: 'missing' } }, undefined],
  ],
);

cases(
  'completed media ID',
  status.completedMediaId,
  { snapshot: { ...runtime(), jobs }, lastCompletedMediaId: '' },
  [
    ['prefers the remembered ID', { lastCompletedMediaId: 'remembered' }, 'remembered'],
    ['has no recorded output', {}, ''],
    [
      'finds the job for the last output',
      { snapshot: { ...runtime({ last_output_path: first.output_path }), jobs } },
      photo.id,
    ],
    [
      'has an unknown last output',
      { snapshot: { ...runtime({ last_output_path: '/unknown' }), jobs } },
      '',
    ],
  ],
);

cases(
  'completion elsewhere',
  status.completeBelongsElsewhere,
  {
    snapshot: runtime({ status_title: 'Complete' }),
    selectedOutputPath: '',
    selectedMedia: photo,
    completedMediaId: video.id,
  },
  [
    ['shows a completion for another item', {}, true],
    [
      'also identifies a kept partial result',
      { snapshot: runtime({ status_title: 'Stopped, kept 3 frames' }) },
      true,
    ],
    ['has no selection', { selectedMedia: undefined }, true],
    ['displays a selected output', { selectedOutputPath: '/selected' }, false],
    ['finished the selected item', { completedMediaId: photo.id }, false],
    ['is a warning', { snapshot: runtime({ status_title: 'Warning' }) }, false],
  ],
);

const cpu = snapshot.capabilities.devices.find((device) => device.id === 'cpu')!;
cases(
  'idle hardware tag',
  status.idleHardwareTag,
  {
    settings: snapshot.settings,
    editingDevice: undefined,
    activeDevice: undefined,
    plan: [],
    snapshot,
  },
  [
    ['has no detected hardware', {}, 'detecting hardware'],
    ['uses the active CPU', { activeDevice: cpu }, 'CPU'],
    [
      'needs an editing GPU',
      { settings: { ...snapshot.settings, task: 'edit' }, activeDevice: cpu },
      'no supported GPU',
    ],
    [
      'uses the editing route',
      { settings: { ...snapshot.settings, task: 'edit' }, editingDevice: cpu },
      'CPU',
    ],
  ],
);

const failed = job({ id: 'failed', status: 'failed' });
const newestFailure = job({ id: 'later', media_id: video.id, status: 'failed', created_at: 2 });
cases(
  'failed media ID',
  status.failedMediaId,
  {
    snapshot: { jobs: [first, failed, newestFailure] },
    lastFailureJobId: '',
    lastFailureMediaId: '',
  },
  [
    [
      'uses the remembered medium first',
      { lastFailureMediaId: 'remembered', lastFailureJobId: failed.id },
      'remembered',
    ],
    ['finds the stored job ID', { lastFailureJobId: failed.id }, photo.id],
    ['falls back to the newest failed job', { lastFailureJobId: 'missing' }, video.id],
    ['has no stored job ID', {}, video.id],
    ['has no failed job', { snapshot: { jobs: [first] } }, ''],
  ],
);

const editModel = snapshot.edit.models[0].model_id;
const upscaleModel = snapshot.catalog.models[0].model_id;
cases('job outcome kind', status.jobOutcomeKind, { job: undefined, snapshot }, [
  ['has no job', {}, undefined],
  [
    'prefers the media kind for a video',
    { job: job({ media_kind: 'video', work_key: '"edit_job_request"' }) },
    'video',
  ],
  [
    'recognizes an edit request key',
    { job: job({ work_key: '"edit_job_request"', model_id: upscaleModel }) },
    'edit',
  ],
  [
    'recognizes an upscale request key',
    { job: job({ work_key: '"job_request"', model_id: editModel }) },
    'upscale',
  ],
  ['finds an editing model', { job: job({ model_id: editModel }) }, 'edit'],
  ['finds an upscale model', { job: job({ model_id: upscaleModel }) }, 'upscale'],
  ['has an unknown model', { job: job({ model_id: 'missing' }) }, undefined],
  ['has no request key or model', { job: first }, undefined],
]);

cases(
  'shown result kind',
  status.shownOutcomeKind,
  {
    selectedMedia: photo,
    videoResult: { kind: 'video' },
    showingRow: { kind: 'edit' },
  },
  [
    ['uses the image row', {}, 'edit'],
    ['uses the video row for a video selection', { selectedMedia: video }, 'video'],
    [
      'has no selected medium or image row',
      { selectedMedia: undefined, showingRow: undefined },
      undefined,
    ],
    [
      'uses no image row for a video without a result',
      { selectedMedia: video, videoResult: undefined },
      undefined,
    ],
  ],
);

cases(
  'outcome from another task',
  status.outcomeFromOtherTask,
  {
    selectedMedia: photo,
    selectedPinned: false,
    settings: { task: 'upscale' },
    shownOutcomeKind: 'edit',
  },
  [
    ['identifies an unpinned edit while upscaling', {}, true],
    ['preserves a pinned edit', { selectedPinned: true }, false],
    ['ignores videos', { selectedMedia: video }, false],
    ['has no selected medium', { selectedMedia: undefined }, false],
    ['has no chosen task', { settings: { task: '' } }, false],
    ['has no recorded kind', { shownOutcomeKind: undefined }, false],
    ['groups restore with upscale', { shownOutcomeKind: 'restore' }, false],
  ],
);

cases(
  'failure belongs elsewhere',
  status.failureBelongsElsewhere,
  {
    outcomeFromOtherTask: false,
    failedMediaId: photo.id,
    selectedMedia: photo,
    selectedLatestJob: failed,
  },
  [
    ['belongs to the selection', {}, false],
    ['is from another task', { outcomeFromOtherTask: true }, true],
    ['is for an unselected medium', { selectedMedia: video }, true],
    ['has no selected medium', { selectedMedia: undefined }, true],
    ['has been followed by a successful job', { selectedLatestJob: first }, true],
    [
      'has no failed media ID or latest job',
      { failedMediaId: '', selectedLatestJob: undefined },
      false,
    ],
  ],
);

cases('batch failure title', status.batchFailureTitle, { snapshot: runtime() }, [
  [
    'matches the complete batch title',
    { snapshot: runtime({ status_title: '2 of 10 could not be saved' }) },
    true,
  ],
  ['ignores ordinary failure', { snapshot: runtime({ status_title: 'Could not finish' }) }, false],
  [
    'rejects an extra suffix',
    { snapshot: runtime({ status_title: '2 of 10 could not be saved.' }) },
    false,
  ],
]);

cases(
  'pinned selection',
  status.selectedPinned,
  {
    selectedMedia: photo,
    videoChoice: { pinned: true },
    pairChoices: { [photo.id]: { pinned: true } },
  },
  [
    ['uses the image pair', {}, true],
    ['has no image pair', { pairChoices: {} }, false],
    ['uses the video choice', { selectedMedia: video }, true],
    [
      'has an unpinned video choice',
      { selectedMedia: video, videoChoice: { pinned: false } },
      false,
    ],
    ['has no selected medium', { selectedMedia: undefined }, false],
  ],
);

cases(
  'cancelled selection',
  status.selectedCancelled,
  {
    snapshot: runtime(),
    selectedLatestJob: job({ status: 'cancelled' }),
    selectedPinned: false,
    outcomeFromOtherTask: false,
  },
  [
    ['shows cancellation for the idle selection', {}, true],
    ['has an active job', { snapshot: runtime({ active_job_id: 'busy' }) }, false],
    ['has no cancelled job', { selectedLatestJob: first }, false],
    ['keeps a pinned result', { selectedPinned: true }, false],
    ['belongs to another task', { outcomeFromOtherTask: true }, false],
  ],
);

cases(
  'latest job failed',
  status.latestJobFailed,
  {
    snapshot: runtime(),
    selectedLatestJob: failed,
    pairChoices: {},
  },
  [
    ['owns a failure while idle', {}, true],
    ['has an active job', { snapshot: runtime({ active_job_id: 'busy' }) }, false],
    ['has no failed job', { selectedLatestJob: undefined }, false],
    [
      'keeps the pinned pair of the failed job',
      { pairChoices: { [photo.id]: { pinned: true } } },
      false,
    ],
  ],
);

cases(
  'failed selection',
  status.selectedFailed,
  {
    snapshot: runtime({ status_title: 'Could not finish' }),
    latestJobFailed: true,
    outcomeFromOtherTask: false,
    batchFailureTitle: false,
  },
  [
    ['shows the individual failure', {}, true],
    ['shows the batch failure', { snapshot: runtime(), batchFailureTitle: true }, true],
    ['hides the failure without a matching title', { snapshot: runtime() }, false],
    ['has a successful latest job', { latestJobFailed: false }, false],
    ['belongs to another task', { outcomeFromOtherTask: true }, false],
  ],
);

cases(
  'interrupted selection',
  status.selectedInterrupted,
  {
    snapshot: runtime(),
    selectedLatestJob: job({ status: 'interrupted' }),
    selectedPinned: false,
    outcomeFromOtherTask: false,
  },
  [
    ['shows interruption when the worker is ready', {}, true],
    ['has an active job', { snapshot: runtime({ active_job_id: 'busy' }) }, false],
    ['has no interrupted job', { selectedLatestJob: first }, false],
    ['keeps a pinned result', { selectedPinned: true }, false],
    ['belongs to another task', { outcomeFromOtherTask: true }, false],
    ['waits for the worker', { snapshot: runtime({ worker: 'starting' }) }, false],
    ['preserves the warning', { snapshot: runtime({ status_title: 'Warning' }) }, false],
  ],
);

cases(
  'runtime outcome elsewhere',
  status.statusOutcomeElsewhere,
  {
    snapshot: runtime(),
    completeBelongsElsewhere: false,
    failureBelongsElsewhere: false,
    selectedCancelled: false,
  },
  [
    ['has no runtime outcome', {}, false],
    ['has an unrelated completion', { completeBelongsElsewhere: true }, true],
    [
      'has an unrelated failure',
      { snapshot: runtime({ status_title: 'Could not finish' }), failureBelongsElsewhere: true },
      true,
    ],
    [
      'shows a failure for the selection',
      { snapshot: runtime({ status_title: 'Could not finish' }) },
      false,
    ],
    ['has an unrelated cancellation', { snapshot: runtime({ status_title: 'Cancelled' }) }, true],
    [
      'shows the cancellation for the selection',
      { snapshot: runtime({ status_title: 'Cancelled' }), selectedCancelled: true },
      false,
    ],
  ],
);

const kept = 'Stopped, kept 3 frames';
cases(
  'kept result title',
  status.selectedKeptTitle,
  {
    selectedOutputPath: '/kept',
    outcomeFromOtherTask: false,
    videoResult: undefined,
    showingRow: undefined,
    selectedLatestJob: undefined,
  },
  [
    [
      'prefers video notes',
      {
        videoResult: { notes: kept + '. Video details.' },
        showingRow: { notes: 'Stopped, kept tiles' },
      },
      kept,
    ],
    [
      'falls back to row notes',
      { videoResult: { notes: 'Other' }, showingRow: { notes: kept } },
      kept,
    ],
    ['falls back to the job message', { selectedLatestJob: job({ error: kept }) }, kept],
    ['has no kept label', {}, ''],
    ['needs a selected output', { selectedOutputPath: '', videoResult: { notes: kept } }, ''],
    ['belongs to another task', { outcomeFromOtherTask: true, videoResult: { notes: kept } }, ''],
  ],
);

it.each(['Complete', kept, 'Could not finish', 'Cancelled', 'Ready', 'Interrupted'])(
  'recognizes the runtime outcome title %s',
  (status_title) => {
    expect(status.outcomeTitleOnRuntime({ snapshot: runtime({ status_title }) })).toBe(
      status_title !== 'Ready' && status_title !== 'Interrupted',
    );
  },
);

const batchTitle = '2 of 4 could not be saved';
const batch = runtime({ status_title: batchTitle });
const otherOutput = runtime({ last_output_path: '/another', status_title: 'Warning' });
const titleDefaults = {
  snapshot: runtime(),
  selectedCancelled: false,
  selectedInterrupted: false,
  selectedFailed: false,
  batchFailureTitle: false,
  outcomeFromOtherTask: false,
  outcomeTitleOnRuntime: false,
  selectedKeptTitle: '',
  statusOutcomeElsewhere: false,
  selectedOutputPath: '',
};

cases('effective status title', status.effectiveStatusTitle, titleDefaults, [
  [
    'uses the runtime title by default',
    { snapshot: runtime({ status_title: 'Warning' }) },
    'Warning',
  ],
  [
    'prioritizes cancellation over interruption',
    { selectedCancelled: true, selectedInterrupted: true },
    'Cancelled',
  ],
  ['shows interruption', { selectedInterrupted: true }, 'Interrupted'],
  ['shows an individual failure', { selectedFailed: true }, 'Could not finish'],
  [
    'keeps the batch title for a failed selection',
    { selectedFailed: true, batchFailureTitle: true, snapshot: batch },
    batchTitle,
  ],
  [
    'hides another task’s runtime outcome',
    { outcomeFromOtherTask: true, outcomeTitleOnRuntime: true },
    'Ready',
  ],
  [
    'hides another task’s batch failure',
    { outcomeFromOtherTask: true, batchFailureTitle: true, snapshot: batch },
    'Ready',
  ],
  [
    'keeps another task’s non-outcome title',
    { outcomeFromOtherTask: true, snapshot: runtime({ status_title: 'Warning' }) },
    'Warning',
  ],
  [
    'keeps a batch title over a kept result',
    { batchFailureTitle: true, snapshot: batch, selectedKeptTitle: kept },
    batchTitle,
  ],
  [
    'shows a kept result when the runtime outcome is elsewhere',
    { selectedKeptTitle: kept, statusOutcomeElsewhere: true },
    kept,
  ],
  [
    'shows a kept result when the output paths differ',
    { selectedKeptTitle: kept, snapshot: otherOutput, selectedOutputPath: '/kept' },
    kept,
  ],
  [
    'keeps the runtime title when the kept path is the same',
    { selectedKeptTitle: kept, snapshot: otherOutput, selectedOutputPath: '/another' },
    'Warning',
  ],
  [
    'shows a kept result instead of Complete',
    { selectedKeptTitle: kept, snapshot: runtime({ status_title: 'Complete' }) },
    kept,
  ],
  [
    'shows Complete for a selected output when the outcome is elsewhere',
    { statusOutcomeElsewhere: true, selectedOutputPath: '/kept' },
    'Complete',
  ],
  [
    'shows Ready without a selected output when the outcome is elsewhere',
    { statusOutcomeElsewhere: true },
    'Ready',
  ],
]);

const detailDefaults = {
  snapshot: runtime(),
  selectedCancelled: false,
  selectedInterrupted: false,
  selectedFailed: false,
  batchFailureTitle: false,
  outcomeFromOtherTask: false,
  outcomeTitleOnRuntime: false,
  statusOutcomeElsewhere: false,
  selectedOutputPath: '',
  selectedLatestJob: undefined,
  runningStatusDetail: 'Working.',
  showingRow: undefined,
  videoResult: undefined,
  effectiveStatusTitle: 'Ready',
};
const readyDetail = 'The engine is ready.';
const outputWritten = 'Saved.';

it.each([
  {
    runningStatusDetail:
      'FITS WCS coordinates were omitted because distortion lookup tables cannot be saved.',
  },
  {
    statusOutcomeElsewhere: true,
    selectedOutputPath: '/selected',
    showingRow: {
      notes: 'FITS WCS coordinates were omitted because distortion lookup tables cannot be saved.',
    },
  },
  {
    selectedOutputPath: '/selected',
    snapshot: otherOutput,
    effectiveStatusTitle: 'Complete',
    showingRow: {
      notes: 'FITS WCS coordinates were omitted because distortion lookup tables cannot be saved.',
    },
  },
])('translates the FITS lookup WCS omission note for the selected result', (input) => {
  expect(
    status.effectiveStatusDetail({ ...detailDefaults, ...input }, (key, params) =>
      translate(key, params, 'de'),
    ),
  ).toBe(
    'Die FITS-WCS-Koordinaten wurden weggelassen, weil die Verzerrungstabellen nicht gespeichert werden können.',
  );
});

cases('effective status detail', status.effectiveStatusDetail, detailDefaults, [
  ['uses the running detail by default', {}, 'Working.'],
  [
    'shows the cancellation error',
    { selectedCancelled: true, selectedLatestJob: job({ error: 'Stopped by user.' }) },
    'Stopped by user.',
  ],
  ['falls back to the cancellation text', { selectedCancelled: true }, 'Cancelled.'],
  [
    'explains the interrupted job',
    {
      selectedInterrupted: true,
      selectedLatestJob: job({ error: 'The desktop host stopped before the job finished.' }),
    },
    'LocalSR closed before this job finished.',
  ],
  [
    'shows the selected failure before the runtime failure',
    {
      selectedFailed: true,
      selectedLatestJob: job({ error: 'Disk full.' }),
      snapshot: runtime({ status_detail: 'Other.' }),
    },
    'Disk full.',
  ],
  [
    'falls back to the runtime failure',
    { selectedFailed: true, snapshot: runtime({ status_detail: 'Disk full.' }) },
    'Disk full.',
  ],
  [
    'falls back to the generic failure detail',
    { selectedFailed: true },
    'Could not finish the job.',
  ],
  [
    'replaces another task’s outcome with ready detail',
    { outcomeFromOtherTask: true, outcomeTitleOnRuntime: true },
    readyDetail,
  ],
  [
    'replaces another task’s batch failure when the worker is ready',
    { outcomeFromOtherTask: true, batchFailureTitle: true, snapshot: batch },
    readyDetail,
  ],
  [
    'hides another task’s outcome while the worker is starting',
    {
      outcomeFromOtherTask: true,
      outcomeTitleOnRuntime: true,
      snapshot: runtime({ worker: 'starting' }),
    },
    '',
  ],
  [
    'hides detail for another task’s output',
    { outcomeFromOtherTask: true, selectedOutputPath: '/selected', snapshot: otherOutput },
    readyDetail,
  ],
  [
    'keeps running detail when another task has no displayed outcome',
    { outcomeFromOtherTask: true },
    'Working.',
  ],
  [
    'uses the batch failure detail',
    { batchFailureTitle: true, snapshot: runtime({ status_detail: 'Disk full.' }) },
    'Disk full.',
  ],
  [
    'falls back to generic batch failure detail',
    { batchFailureTitle: true },
    'One or more items could not be saved.',
  ],
  [
    'prefers image notes for a selected output',
    {
      statusOutcomeElsewhere: true,
      selectedOutputPath: '/selected',
      showingRow: { notes: 'Image notes' },
      videoResult: { notes: 'Video notes' },
    },
    'Image notes',
  ],
  [
    'uses video notes when the image has none',
    {
      statusOutcomeElsewhere: true,
      selectedOutputPath: '/selected',
      videoResult: { notes: 'Video notes' },
    },
    'Video notes',
  ],
  [
    'uses the success fallback without result notes',
    { statusOutcomeElsewhere: true, selectedOutputPath: '/selected' },
    outputWritten,
  ],
  [
    'uses ready detail when the outcome is elsewhere',
    { statusOutcomeElsewhere: true },
    readyDetail,
  ],
  [
    'leaves the detail empty while the worker starts and the outcome is elsewhere',
    { statusOutcomeElsewhere: true, snapshot: runtime({ worker: 'starting' }) },
    '',
  ],
  [
    'keeps a different completed output’s own detail',
    {
      selectedOutputPath: '/selected',
      snapshot: otherOutput,
      effectiveStatusTitle: 'Complete',
      showingRow: { notes: 'Image notes' },
    },
    'Image notes',
  ],
  [
    'keeps a different partial output’s own detail',
    {
      selectedOutputPath: '/selected',
      snapshot: otherOutput,
      effectiveStatusTitle: kept,
      videoResult: { notes: 'Video notes' },
    },
    'Video notes',
  ],
  [
    'uses the success fallback for a different output without result notes',
    { selectedOutputPath: '/selected', snapshot: otherOutput, effectiveStatusTitle: 'Complete' },
    outputWritten,
  ],
  [
    'uses running detail for the runtime output',
    { selectedOutputPath: '/another', snapshot: otherOutput, effectiveStatusTitle: 'Complete' },
    'Working.',
  ],
  [
    'formats a runtime failure',
    { effectiveStatusTitle: 'Could not finish', runningStatusDetail: ' Disk full. ' },
    'Disk full.',
  ],
]);

const summary = '200 × 100 → 400 × 200 · CPU';
cases(
  'idle summary',
  status.idleSummary,
  {
    selectedMedia: photo,
    effectiveStatusTitle: 'Ready',
    selectedOutputPath: '',
    activeDownload: '',
    preparing: false,
    booting: false,
    sizeProblem: '',
    canStart: true,
    canPrepare: false,
    outputDimensions: '400 × 200',
    idleHardwareTag: 'CPU',
  },
  [
    ['includes the input and output dimensions', {}, summary],
    [
      'includes dimensions while models can be prepared',
      { canStart: false, canPrepare: true },
      summary,
    ],
    [
      'uses Ready after a completion without an output',
      { effectiveStatusTitle: 'Complete' },
      summary,
    ],
    ...['Model ready', 'Download paused', 'Download stopped', 'Cancelled'].map(
      (effectiveStatusTitle): [string, { effectiveStatusTitle: string }, string] => [
        'allows the status ' + effectiveStatusTitle,
        { effectiveStatusTitle },
        summary,
      ],
    ),
    [
      'omits the summary for a selected completed output',
      { effectiveStatusTitle: 'Complete', selectedOutputPath: '/selected' },
      '',
    ],
    ['omits the summary for warnings', { effectiveStatusTitle: 'Warning' }, ''],
    ['omits the summary without a selection', { selectedMedia: undefined }, ''],
    ['omits the summary while downloading', { activeDownload: 'model' }, ''],
    ['omits the summary while preparing', { preparing: true }, ''],
    ['omits the summary while booting', { booting: true }, ''],
    [
      'shows the probe error before a size problem',
      {
        selectedMedia: { ...photo, probe_status: 'failed', error: 'Unreadable.' },
        sizeProblem: 'Too wide.',
      },
      'Unreadable.',
    ],
    [
      'shows the invalid size when dimensions are known',
      { sizeProblem: 'Too wide.' },
      '200 × 100 → Invalid size · Too wide.',
    ],
    [
      'shows the invalid size without known dimensions',
      { selectedMedia: { ...photo, width: 0 }, sizeProblem: 'Too wide.' },
      'Invalid size · Too wide.',
    ],
    ['omits the summary when neither start nor prepare is possible', { canStart: false }, ''],
  ],
);

it('names the model of the step that runs, not the upscaler after it (A2-08)', () => {
  const snapshot = demoSnapshot();
  const fbcnn = snapshot.catalog.models.find((model) => model.model_id === 'fbcnn_color');
  expect(fbcnn).toBeDefined();
  const step = (model_id: string, kind: string, state: 'waiting' | 'running' | 'done') => ({
    kind,
    fix: '',
    model_id,
    state,
    note: '',
    preview_url: '',
    kept: false,
  });
  const job = { model_id: 'localsr_quick_x4_v1' };
  snapshot.runtime.job_steps = [
    step('fbcnn_color', 'deblock', 'running'),
    step('localsr_quick_x4_v1', 'upscale', 'waiting'),
  ];
  expect(status.runningStepModelName(snapshot, job)).toBe('FBCNN Color');
  // The upscaler's own step: the job's own name stays.
  snapshot.runtime.job_steps = [
    step('fbcnn_color', 'deblock', 'done'),
    step('localsr_quick_x4_v1', 'upscale', 'running'),
  ];
  expect(status.runningStepModelName(snapshot, job)).toBe('');
  // The face pass runs inside the upscaler.
  snapshot.runtime.job_steps = [
    step('localsr_quick_x4_v1', 'upscale', 'running'),
    step('gfpgan', 'face_restore', 'running'),
  ];
  expect(status.runningStepModelName(snapshot, job)).toBe('');
  snapshot.runtime.job_steps = [step('fbcnn_color', 'deblock', 'running')];
  expect(status.runningStepModelName(snapshot, job)).toBe('');
});

it('matches SOV stopped-kept titles when the placeholder starts the template', () => {
  const sovTr = (key: string, params?: Record<string, string | number>) =>
    key === 'statusBar.status.stoppedKept' ? `${params?.part ?? ''} を保持して停止` : key;
  expect(status.isStoppedKeptTitle('3 秒 を保持して停止', sovTr as typeof translate)).toBe(true);
  expect(status.isStoppedKeptTitle('完了', sovTr as typeof translate)).toBe(false);
});
