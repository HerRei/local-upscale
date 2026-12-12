import { describe, expect, it } from 'vitest';
import { addLabels, editJobLabel, jobCountText, queueMatch } from './queueRun';
import type { JobRecord } from './types';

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
  it('trusts the host when it says what matches', () => {
    expect(
      queueMatch({ id: 'p1', kind: 'image', queue_match: 'waiting' }, [], none, 'k', 'edit', ''),
    ).toBe('waiting');
    expect(
      queueMatch({ id: 'p1', kind: 'image', queue_match: null }, [job({})], none, 'k', 'edit', ''),
    ).toBeNull();
  });
  it('knows a job the window queued by its recipe key', () => {
    const recorded = new Map([['p1', new Set(['a'])]]);
    const open = [job({ status: 'running' })];
    expect(queueMatch({ id: 'p1', kind: 'image' }, open, recorded, 'a', 'upscale', '')).toBe(
      'running',
    );
    expect(queueMatch({ id: 'p1', kind: 'image' }, open, recorded, 'b', 'upscale', '')).toBeNull();
  });
  it('does not count an ended job', () => {
    expect(
      queueMatch(
        { id: 'p1', kind: 'image' },
        [job({ status: 'completed' })],
        none,
        'a',
        'upscale',
        '',
      ),
    ).toBeNull();
  });
  it('matches an unknown job by its kind, an edit also by its label', () => {
    const edit = job({ kind: 'edit', label: 'Make the sky warmer' });
    expect(
      queueMatch({ id: 'p1', kind: 'image' }, [edit], none, 'a', 'edit', 'Make the sky warmer'),
    ).toBe('waiting');
    expect(
      queueMatch({ id: 'p1', kind: 'image' }, [edit], none, 'a', 'edit', 'Remove the cable'),
    ).toBeNull();
    expect(queueMatch({ id: 'p1', kind: 'image' }, [edit], none, 'a', 'upscale', '')).toBeNull();
    // An older host sends no kind: an edit is never matched by a job of unknown kind.
    expect(queueMatch({ id: 'p1', kind: 'image' }, [job({})], none, 'a', 'edit', 'x')).toBeNull();
    expect(queueMatch({ id: 'p1', kind: 'image' }, [job({})], none, 'a', 'upscale', '')).toBe(
      'waiting',
    );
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
