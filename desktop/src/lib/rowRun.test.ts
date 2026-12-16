import { describe, expect, it } from 'vitest';
import {
  beingWorkedOn,
  followAllowed,
  formatTook,
  keepSameRows,
  liveQueueRow,
  plainFailureReason,
  photoRuns,
  queueRowStates,
  rowRun,
  waitingOrder,
} from './rowRun';
import type { JobRecord, JobStep, MediaItem, UiSettings } from './types';

const job = (id: string, media: string, extra: Partial<JobRecord> = {}): JobRecord => ({
  id,
  media_id: media,
  media_name: `${media}.jpg`,
  media_kind: 'image',
  status: 'queued',
  progress: 0,
  output_path: '',
  error: '',
  created_at: 1000,
  model_label: 'SPAN ×4',
  ...extra,
});

describe('rowRun', () => {
  it('shows the running picture with its own progress and moves the model to the tooltip', () => {
    const jobs = [job('a', 'p1', { status: 'running', progress: 37.6 }), job('b', 'p2')];
    expect(rowRun(jobs, 'p1', 'a')).toMatchObject({
      kind: 'running',
      progress: 37.6,
      text: 'Running · 38%',
      title: 'Running SPAN ×4',
    });
  });

  it('reads Saving… from 99.5 % until the job completes, then Done', () => {
    const at = (progress: number) =>
      rowRun([job('a', 'p1', { status: 'running', progress })], 'p1', 'a');
    expect(at(99)).toMatchObject({ kind: 'running', progress: 99, text: 'Running' });
    expect(at(99.5)).toMatchObject({ kind: 'running', progress: 100, text: 'Saving…' });
    expect(at(100)).toMatchObject({ kind: 'running', progress: 100, text: 'Saving…' });
    const done = [
      job('a', 'p1', { status: 'completed', progress: 100, elapsed_seconds: 31 }),
      job('b', 'p2', { status: 'running', progress: 10 }),
    ];
    expect(rowRun(done, 'p1', 'b')).toMatchObject({ kind: 'done', text: 'Done · 31 s' });
  });

  it('reads Stopping… for a picture whose job is being cancelled', () => {
    expect(
      rowRun([job('a', 'p1', { status: 'cancelling', progress: 60 })], 'p1', 'a'),
    ).toMatchObject({
      kind: 'running',
      progress: null,
      text: 'Stopping…',
    });
  });

  it('gives each of two lanes its own progress', () => {
    const jobs = [
      job('a', 'p1', { status: 'running', progress: 38 }),
      job('b', 'p2', { status: 'running', progress: 71 }),
      job('c', 'p3'),
    ];
    expect(rowRun(jobs, 'p1', 'a').progress).toBe(38);
    expect(rowRun(jobs, 'p2', 'a')).toMatchObject({ progress: 71, text: 'Running · 71%' });
    expect(rowRun(jobs, 'p3', 'a')).toMatchObject({ kind: 'queued', text: 'Waiting · 1 of 1' });
  });

  it('has no progress yet while the job starts or reports 0', () => {
    expect(rowRun([job('a', 'p1', { status: 'starting' })], 'p1', 'a')).toMatchObject({
      kind: 'running',
      progress: null,
      text: 'Running',
    });
    expect(rowRun([job('a', 'p1', { status: 'running' })], 'p1', 'a').progress).toBeNull();
  });

  it('clamps progress to 0..100', () => {
    expect(rowRun([job('a', 'p1', { status: 'running', progress: 140 })], 'p1', 'a').progress).toBe(
      100,
    );
  });

  it('says Waiting with its place for a waiting picture, with the queue length in the tooltip', () => {
    const jobs = [job('a', 'p1'), job('b', 'p1')];
    expect(rowRun(jobs, 'p1', '')).toMatchObject({
      kind: 'queued',
      progress: null,
      text: 'Waiting · 1 of 2',
      title: '2 queued',
    });
  });

  it('shows Done with the elapsed time for a picture finished in this run', () => {
    const jobs = [
      job('a', 'p1', { status: 'completed', progress: 100, elapsed_seconds: 31.2 }),
      job('b', 'p2', { status: 'running', progress: 10, created_at: 1001 }),
    ];
    expect(rowRun(jobs, 'p1', 'b')).toMatchObject({ kind: 'done', text: 'Done · 31 s' });
  });

  it('shows the kept unfinished summary instead of Done for a stopped partial in an active queue', () => {
    const jobs = [
      job('a', 'v1', {
        media_kind: 'video',
        status: 'completed',
        progress: 100,
        elapsed_seconds: 54,
        error: 'Stopped, kept 0:04',
      }),
      job('b', 'v2', { media_kind: 'video', status: 'running', progress: 10, created_at: 1001 }),
    ];
    expect(rowRun(jobs, 'v1', 'b')).toMatchObject({
      kind: 'done',
      text: 'Stopped, kept 0:04',
      title: 'Stopped, kept 0:04 · 54 s',
    });
  });

  it('shows no Done once nothing runs or for an older finished job', () => {
    const done = job('a', 'p1', { status: 'completed', elapsed_seconds: 5 });
    expect(rowRun([done], 'p1', '').kind).toBe('idle');
    const later = job('b', 'p2', { status: 'queued', created_at: 1000 + 3_600_000 });
    expect(rowRun([done, later], 'p1', '').kind).toBe('idle');
  });

  it('leaves a failed picture to its own reason text', () => {
    const jobs = [job('a', 'p1', { status: 'failed' }), job('b', 'p2', { status: 'running' })];
    expect(rowRun(jobs, 'p1', 'b').kind).toBe('idle');
  });

  it('formats the elapsed time', () => {
    expect(formatTook(0.2)).toBe('1 s');
    expect(formatTook(65)).toBe('1 min 5 s');
    expect(formatTook(undefined)).toBe('');
  });

  it('shows live multi-step progress and step title, and indeterminate at 0%', () => {
    const sixSteps = [
      {
        kind: 'stabilise',
        fix: '',
        model_id: '',
        state: 'done' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'restore',
        fix: 'noise',
        model_id: 'denoise_realplksr_1x',
        state: 'done' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'video',
        fix: '',
        model_id: 'span_photo_x4',
        state: 'running' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'deflicker',
        fix: '',
        model_id: '',
        state: 'waiting' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'interpolate',
        fix: '',
        model_id: 'rife_4_26',
        state: 'waiting' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'audio_denoise',
        fix: '',
        model_id: 'deepfilternet3',
        state: 'waiting' as const,
        note: '',
        preview_url: '',
        kept: false,
      },
    ];
    const videoJob = job('v1', 'v1', { media_kind: 'video', status: 'running', progress: 12 });
    const stepNameSettings = { output_scale: 4, task: 'video' as const };

    expect(
      rowRun([videoJob], 'v1', 'v1', { progress: 40, steps: sixSteps, stepNameSettings }),
    ).toMatchObject({
      kind: 'running',
      progress: 40,
      text: 'Step 3 of 6',
      title: 'Step 3 of 6 · Upscale 4×',
    });

    expect(
      rowRun([videoJob, job('v2', 'v2')], 'v1', 'v1', {
        progress: 40,
        steps: sixSteps,
        stepNameSettings,
      }),
    ).toMatchObject({
      kind: 'running',
      progress: 40,
      text: 'Step 3 of 6 · 40%',
      title: 'Step 3 of 6 · Upscale 4×',
    });

    expect(
      rowRun([videoJob], 'v1', 'v1', {
        progress: 75,
        steps: [{ ...sixSteps[2], state: 'running' }],
        stepNameSettings,
      }),
    ).toMatchObject({
      kind: 'running',
      progress: 75,
      text: 'Running',
    });

    const step4Started = sixSteps.map((step, index) => ({
      ...step,
      state: (index < 3 ? 'done' : index === 3 ? 'running' : 'waiting') as
        'done' | 'running' | 'waiting',
    }));
    expect(
      rowRun([videoJob], 'v1', 'v1', { progress: 0, steps: step4Started, stepNameSettings }),
    ).toMatchObject({
      kind: 'running',
      progress: null,
      text: 'Step 4 of 6',
      title: 'Step 4 of 6 · De-flicker',
    });
  });

  it('uses live progress only for the active job, keeping another lane on its own progress', () => {
    const jobs = [
      job('a', 'p1', { status: 'running', progress: 15 }),
      job('b', 'p2', { status: 'running', progress: 71 }),
    ];
    expect(rowRun(jobs, 'p1', 'a', { progress: 82 })).toMatchObject({
      progress: 82,
      text: 'Running · 82%',
    });
    expect(rowRun(jobs, 'p2', 'a', { progress: 82 })).toMatchObject({
      progress: 71,
      text: 'Running · 71%',
    });
  });
});

describe('queueRowStates', () => {
  it('matches the per-row state for mixed jobs, including earlier and later batches', () => {
    const jobs = [
      job('run', 'one', { status: 'running', progress: 42, created_at: 1_000_000 }),
      job('queue', 'one', { created_at: 1_000_001 }),
      job('done', 'two', { status: 'completed', elapsed_seconds: 12, created_at: 400_000 }),
      job('old', 'three', { status: 'completed', created_at: 399_999 }),
      job('failed', 'four', { status: 'failed', error: 'failure', created_at: 1_000_000 }),
      job('older', 'four', { status: 'completed', created_at: 999_999 }),
      job('batch', 'five', { created_at: 1_000_002 }),
      job('video', 'six', { media_kind: 'video', status: 'cancelling', created_at: 1_000_000 }),
    ];
    const engineIds = ['run', 'batch'];
    const states = queueRowStates(jobs, 'run', engineIds);
    for (const id of ['one', 'two', 'three', 'four', 'five', 'six']) {
      expect(states.get(id)?.run).toEqual(rowRun(jobs, id, 'run'));
      expect(states.get(id)?.worked).toBe(beingWorkedOn(jobs, id, engineIds));
    }
    expect(states.get('two')?.run.kind).toBe('done');
    expect(states.get('three')?.run.kind).toBe('idle');
    expect(states.get('four')?.failed?.error).toBe('failure');
    expect(states.get('five')?.worked).toBe(true);
    expect(states.get('missing')).toBeUndefined();
  });

  it('records a cancelled latest job on its row until a newer job runs', () => {
    const jobs = [
      job('stop', 'stopped', {
        status: 'cancelled',
        error: 'Cancelled by the user.',
        created_at: 2_000,
      }),
      job('prev', 'stopped', { status: 'completed', created_at: 1_000 }),
      job('redo', 'redone', { status: 'completed', created_at: 3_000 }),
      job('old-stop', 'redone', { status: 'cancelled', created_at: 2_000 }),
    ];
    const states = queueRowStates(jobs, '', []);
    expect((states.get('stopped') as { cancelled?: JobRecord })?.cancelled?.error).toBe(
      'Cancelled by the user.',
    );
    expect((states.get('redone') as { cancelled?: JobRecord })?.cancelled).toBeUndefined();
  });
});

describe('liveQueueRow', () => {
  const jobs = [
    job('run', 'one', { status: 'running', progress: 10, created_at: 1_000_000 }),
    job('queue', 'one', { created_at: 1_000_001 }),
    job('done', 'two', { status: 'completed', elapsed_seconds: 12, created_at: 999_000 }),
    job('next', 'three', { created_at: 1_000_002 }),
  ];
  const live = {
    progress: 63,
    steps: [
      {
        kind: 'upscale',
        fix: '',
        model_id: 'span',
        state: 'done',
        note: '',
        preview_url: '',
        kept: false,
      },
      {
        kind: 'fix',
        fix: 'noise',
        model_id: 'scunet',
        state: 'running',
        note: '',
        preview_url: '',
        kept: false,
      },
    ] satisfies JobStep[],
  };

  it('gives the active row exactly the state queueRowStates gives it with the live state', () => {
    const rows = queueRowStates(jobs, 'run', ['run']);
    const withLive = queueRowStates(jobs, 'run', ['run'], live);
    const active = liveQueueRow(jobs, rows, 'run', live);
    expect(active?.mediaId).toBe('one');
    expect(active?.state).toEqual(withLive.get('one'));
    expect(active?.state.run.text).toContain('63%');
    // Live state reaches no other row.
    for (const id of ['two', 'three']) expect(rows.get(id)).toEqual(withLive.get(id));
  });

  it('has no row without an active job', () => {
    expect(liveQueueRow(jobs, queueRowStates(jobs, '', []), '', live)).toBeUndefined();
  });
});

describe('keepSameRows', () => {
  it('keeps the objects of rows that read the same and replaces the ones that changed', () => {
    const jobs = [
      job('run', 'one', { status: 'running', progress: 10, created_at: 1_000_000 }),
      job('next', 'two', { created_at: 1_000_001 }),
    ];
    const first = keepSameRows(undefined, queueRowStates(jobs, 'run', []));
    const same = keepSameRows(first, queueRowStates([...jobs], 'run', []));
    expect(same.get('one')).toBe(first.get('one'));
    expect(same.get('two')).toBe(first.get('two'));
    const moved = keepSameRows(
      same,
      queueRowStates([{ ...jobs[0], progress: 20 }, jobs[1]], 'run', []),
    );
    expect(moved.get('one')).not.toBe(first.get('one'));
    expect(moved.get('one')?.run.text).toBe('Running · 20%');
    expect(moved.get('two')).toBe(first.get('two'));
  });
});

describe('followAllowed', () => {
  it('follows only 10 seconds after the last use of the list', () => {
    expect(followAllowed(0, 9_999)).toBe(false);
    expect(followAllowed(0, 10_000)).toBe(true);
    expect(followAllowed(-Infinity, 1)).toBe(true);
  });
});

describe('plainFailureReason', () => {
  it('turns raw FFmpeg stderr into one plain sentence and leaves plain errors intact', () => {
    expect(
      plainFailureReason(
        'External FFmpeg failed during external_encode: [libx265 @ 0x55a] Cannot open encoder\nConversion failed!',
      ),
    ).toBe('FFmpeg could not encode the video; try another codec or format.');
    expect(
      plainFailureReason(
        'External FFmpeg failed during external_decode: [mov,mp4 @ 0x7f] Invalid data found',
      ),
    ).toBe('FFmpeg could not read the source video.');
    expect(
      plainFailureReason(
        '[avfilter @ 0x1234] Error initializing output stream\nConversion failed!',
      ),
    ).toBe('Could not export the video with the chosen codec or format.');
    expect(plainFailureReason('Out of GPU memory.')).toBe('Out of GPU memory.');
    expect(plainFailureReason('boom')).toBe('boom');
    expect(plainFailureReason('')).toBe('');
  });
});

it('runs paint-only work for photos with marks for an enabled step', () => {
  const photo: MediaItem = {
    id: 'photo',
    path: '/photo.png',
    name: 'photo.png',
    kind: 'image',
    width: 5000,
    height: 1000,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: false,
  };
  const settings: Pick<UiSettings, 'task' | 'step_stages'> = {
    task: 'upscale',
    step_stages: [{ step: 'remove' }],
  };
  expect(photoRuns(photo, false, settings, false)).toBe(true);
  expect(photoRuns(photo, true, settings, false)).toBe(false);
  expect(photoRuns({ ...photo, repair_marks: 1 }, true, settings, false)).toBe(false);
  expect(photoRuns({ ...photo, remove_marks: 1 }, true, settings, false)).toBe(true);
});

describe('waitingOrder', () => {
  it('follows queue_position over created_at when the host provides it', () => {
    const jobs = [
      job('j2', 'p2', { created_at: 1002, queue_position: 2 }),
      job('j3', 'p3', { created_at: 1003, queue_position: 1 }),
    ];
    const order = waitingOrder(jobs);
    expect(order.get('j3')).toEqual({ i: 1, n: 2 });
    expect(order.get('j2')).toEqual({ i: 2, n: 2 });
  });
});
