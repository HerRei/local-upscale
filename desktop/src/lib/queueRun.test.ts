import { describe, expect, it } from 'vitest';
import {
  addLabels,
  editJobLabel,
  jobCountText,
  photoJobLabel,
  queueFailureNote,
  queueMatch,
  queueSummary,
  skippedNote,
  unqueued,
  type WantedJob,
} from './queueRun';
import { translate } from './i18n';
import { plainFailureReason } from './rowRun';
import type { JobRecord, MediaItem, QueueSummary } from './types';

const job = (over: Partial<JobRecord>): JobRecord => ({
  id: 'j1',
  media_id: 'p1',
  media_name: 'p1.png',
  media_kind: 'image',
  status: 'queued',
  progress: 0,
  output_path: '',
  error: '',
  created_at: 1,
  ...over,
});

describe('queueMatch', () => {
  const none = new Map<string, Set<string>>();
  const wanted = (over: Partial<WantedJob> = {}): WantedJob => ({
    label: 'Upscale 4×',
    exact: true,
    model: 'RealPLKSR Photo',
    ...over,
  });
  it('knows a job the window queued by its recipe key', () => {
    const recorded = new Map([['p1', new Set(['a'])]]);
    const open = [job({ status: 'running' })];
    expect(queueMatch('p1', open, recorded, 'a', 'upscale', wanted())).toBe('running');
    expect(queueMatch('p1', open, recorded, 'b', 'upscale', wanted())).toBeNull();
  });
  it('does not count an ended job', () => {
    expect(
      queueMatch('p1', [job({ status: 'completed' })], none, 'a', 'upscale', wanted()),
    ).toBeNull();
  });
  it('stops scanning as soon as it finds a matching open job', () => {
    let laterReads = 0;
    const open = [
      job({ status: 'running' }),
      {
        ...job({ id: 'j2' }),
        get media_id() {
          laterReads++;
          return 'p2';
        },
      },
    ];
    expect(queueMatch('p1', open, none, 'a', 'upscale', wanted())).toBe('running');
    expect(laterReads).toBe(0);
  });
  it('matches an edit by its kind and label, never by a cut label', () => {
    const edit = job({ kind: 'edit', label: 'Make the sky warmer' });
    const same = wanted({ label: 'Make the sky warmer' });
    expect(queueMatch('p1', [edit], none, 'a', 'edit', same)).toBe('waiting');
    expect(queueMatch('p1', [edit], none, 'a', 'edit', wanted({ label: 'Remove the cable' }))).toBe(
      null,
    );
    expect(queueMatch('p1', [edit], none, 'a', 'upscale', wanted())).toBeNull();
    const cut = job({ kind: 'edit', label: 'A very long instruction about the whole sky…' });
    expect(
      queueMatch('p1', [cut], none, 'a', 'edit', wanted({ label: cut.label, exact: false })),
    ).toBeNull();
  });
  it('sees a photo job for another size or another model as a different job', () => {
    const open = job({ kind: 'upscale', label: 'Upscale 4×', model_name: 'RealPLKSR Photo' });
    expect(queueMatch('p1', [open], none, 'a', 'upscale', wanted())).toBe('waiting');
    expect(queueMatch('p1', [open], none, 'a', 'upscale', wanted({ label: 'Upscale 2×' }))).toBe(
      null,
    );
    expect(queueMatch('p1', [open], none, 'a', 'upscale', wanted({ model: 'Other model' }))).toBe(
      null,
    );
    // Not knowing the model of either side proves nothing against the match.
    expect(queueMatch('p1', [open], none, 'a', 'upscale', wanted({ model: '' }))).toBe('waiting');
  });
  it('treats an older host that names no kind as before', () => {
    expect(queueMatch('p1', [job({})], none, 'a', 'edit', wanted({ label: 'x' }))).toBeNull();
    expect(queueMatch('p1', [job({})], none, 'a', 'upscale', wanted())).toBe('waiting');
  });
});

describe('photoJobLabel', () => {
  it('words a job the way the host does', () => {
    expect(photoJobLabel('upscale', 4)).toBe('Upscale 4×');
    expect(photoJobLabel('upscale', 1)).toBe('Upscale');
    expect(photoJobLabel('restore', 1)).toBe('Restore');
  });
});

describe('addLabels', () => {
  it('names the buttons by how many a press would add', () => {
    expect(addLabels(1, 1, true)).toEqual({ pair: false });
    expect(addLabels(3, 3, true)).toEqual({ pair: true, rest: 'Add all 3' });
    expect(addLabels(3, 2, true)).toEqual({ pair: true, rest: 'Add 2 to queue' });
    expect(addLabels(3, 1, true)).toEqual({ pair: false });
    expect(addLabels(3, 1, false)).toEqual({ pair: true, rest: 'Add 1 to queue' });
    expect(addLabels(3, 0, false)).toEqual({ pair: false });
  });
});

describe('editJobLabel', () => {
  it('cuts to 40 characters and marks a cut only', () => {
    expect(editJobLabel('  Remove   the\ncable ')).toBe('Remove the cable');
    expect(editJobLabel('x'.repeat(40))).toBe('x'.repeat(40));
    expect(editJobLabel('x'.repeat(41))).toBe(`${'x'.repeat(40)}…`);
  });
});

describe('jobCountText', () => {
  it('says job where one file can have several', () => {
    expect(jobCountText(1)).toBe('1 job');
    expect(jobCountText(3)).toBe('3 jobs');
  });
});

describe('unqueued', () => {
  const item = (id: string): MediaItem => ({
    id,
    path: `/${id}.jpg`,
    name: `${id}.jpg`,
    kind: 'image',
    width: 800,
    height: 600,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: false,
  });

  it('returns only media not covered by the running queue', () => {
    const media = [item('p1'), item('p2'), item('p3')];
    const jobs = [
      job({ id: 'j1', media_id: 'p1', status: 'running', created_at: 100 }),
      job({ id: 'j2', media_id: 'p2', status: 'queued', created_at: 100 }),
    ];
    expect(unqueued(media, jobs).map((m) => m.id)).toEqual(['p3']);
  });
});

describe('queueSummary (W-26)', () => {
  it('14 done, 2 cancelled reads as one line without the zero parts', () => {
    const summary: QueueSummary = {
      done: 14,
      failed: 0,
      cancelled: 2,
      skipped: 0,
      seconds: 540,
    };
    expect(queueSummary(summary)).toBe('14 done · 2 cancelled · 9 min');
  });

  it('orders non-zero parts as done, failed, cancelled, skipped, time and omits empty summaries', () => {
    expect(
      queueSummary({
        done: 3,
        failed: 1,
        cancelled: 2,
        skipped: 4,
        seconds: 90,
      }),
    ).toBe('3 done · 1 failed · 2 cancelled · 4 skipped · 2 min');
    expect(queueSummary(undefined)).toBe('');
    expect(queueSummary({ done: 0, failed: 0, cancelled: 0, skipped: 0, seconds: 0 })).toBe('');
  });
});

describe('skippedNote (W-26)', () => {
  it('formats single, shared-reason, and mixed-reason skip notes', () => {
    const webp = 'A WebP image holds at most 16383 pixels on a side.';
    expect(skippedNote([])).toBe('');
    expect(skippedNote([webp])).toBe(`1 photo is skipped: ${webp}`);
    expect(skippedNote([webp, webp])).toBe(`2 photos are skipped: ${webp}`);
    expect(skippedNote([webp, 'File missing.'])).toBe('2 photos are skipped. Their rows say why.');
  });
});

describe('queueFailureNote (A2-14)', () => {
  const failed = (over: Partial<JobRecord>): JobRecord =>
    job({ status: 'failed', progress: 0, ...over });

  it('names the failed photo of the run and says why', () => {
    const jobs = [
      job({ id: 'old', media_name: 'old.png', status: 'failed', created_at: 5 }),
      job({ id: 'a', media_name: 'a.png', status: 'completed', created_at: 10 }),
      failed({
        id: 'b',
        media_name: 'IMG_0412.jpg',
        error: 'ran out of memory, try Safe memory or a smaller tile',
        created_at: 11,
      }),
    ];
    // The reason is the one the row's Failed badge gives in its title.
    const reason = plainFailureReason(jobs[2].error);
    expect(reason).not.toBe('');
    expect(queueFailureNote(jobs, 10)).toBe(`IMG_0412.jpg: ${reason}`);
    // The host's code wins over its text.
    expect(
      queueFailureNote([failed({ media_name: 'c.png', error_code: 'model_missing' })], 1),
    ).toBe(`c.png: ${translate('errors.job.modelMissing')}`);
    expect(queueFailureNote([failed({ media_name: 'd.png' })], 1)).toBe('d.png did not finish.');
  });

  it('names the first of several and counts the others', () => {
    const jobs = [
      failed({ id: 'c', media_name: 'c.png', created_at: 13 }),
      failed({ id: 'b', media_name: 'b.png', created_at: 12 }),
      failed({ id: 'a', media_name: 'a.png', created_at: 11 }),
    ];
    expect(queueFailureNote(jobs, 10)).toBe(
      'a.png and 2 others did not finish. Their rows say why.',
    );
    expect(queueFailureNote(jobs.slice(0, 2), 10)).toBe(
      'b.png and 1 other did not finish. Their rows say why.',
    );
  });

  it('says nothing without a failed job of the run, or for a section preview', () => {
    expect(queueFailureNote([failed({ created_at: 5 })], 10)).toBe('');
    expect(queueFailureNote([failed({ created_at: 11, section: true })], 10)).toBe('');
    expect(queueFailureNote([failed({ created_at: 11 })], null)).toBe('');
  });
});
