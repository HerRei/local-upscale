import { describe, expect, it } from 'vitest';
import {
  frameRange,
  moveHandle,
  openingRange,
  sameRange,
  sectionEstimate,
  sectionPhase,
  sectionLabel,
  sectionTime,
  setIn,
  setOut,
  splitSections,
  type SectionPhaseInput,
} from './videoSection';

const length = (range: { start: number; end: number }) => range.end - range.start;

describe('the opening range', () => {
  it('is five seconds from the playhead, pulled back at the end', () => {
    expect(openingRange(12.4, 151, 25)).toEqual({ start: 12.4, end: 17.4 });
    expect(openingRange(0, 151, 25)).toEqual({ start: 0, end: 5 });
    // 149 s is too late for five seconds: the range ends with the video.
    expect(openingRange(149, 151, 25)).toEqual({ start: 146, end: 151 });
    expect(openingRange(151, 151, 25)).toEqual({ start: 146, end: 151 });
  });

  it('a video of five seconds or less is one range, and an unknown length gives none', () => {
    expect(openingRange(1, 3, 25)).toEqual({ start: 0, end: 3 });
    expect(openingRange(0, 5, 25)).toEqual({ start: 0, end: 5 });
    expect(openingRange(0, 0.4, 25)).toEqual({ start: 0, end: 0.4 });
    expect(openingRange(0, 0, 25)).toBeNull();
    expect(openingRange(0, Number.NaN, 25)).toBeNull();
  });

  it('starts on a frame', () => {
    const range = openingRange(12.43, 151, 25)!;
    expect(Math.abs(range.start * 25 - Math.round(range.start * 25))).toBeLessThan(1e-6);
    // Hundredths of a second without a frame rate.
    expect(openingRange(12.437, 151)).toEqual({ start: 12.43, end: 17.43 });
  });
});

describe('moving an end', () => {
  const range = { start: 10, end: 15 };

  it('I and O set an end at the time given, on a frame', () => {
    expect(setIn(range, 12.01, 100, 25)).toEqual({ start: 12, end: 15 });
    expect(setOut(range, 20.03, 100, 25)).toEqual({ start: 10, end: 20.04 });
  });

  it('O before I moves I, and I after O moves O, to keep one second', () => {
    expect(setOut(range, 5, 100, 25)).toEqual({ start: 4, end: 5 });
    expect(setIn(range, 20, 100, 25)).toEqual({ start: 20, end: 21 });
    expect(setIn(range, 14.6, 100, 25)).toEqual({ start: 14.6, end: 15.6 });
  });

  it('at the ends of the video the other end gives way', () => {
    expect(setIn(range, 100, 100, 25)).toEqual({ start: 99, end: 100 });
    expect(setOut(range, 0, 100, 25)).toEqual({ start: 0, end: 1 });
  });

  it('the range never exceeds 60 s: the other end follows', () => {
    expect(setOut({ start: 0, end: 5 }, 90, 100, 25)).toEqual({ start: 30, end: 90 });
    expect(setIn({ start: 30, end: 90 }, 0, 100, 25)).toEqual({ start: 0, end: 60 });
  });

  it('a video shorter than a second is held whole', () => {
    expect(setIn({ start: 0, end: 0.5 }, 0.2, 0.5, 25)).toEqual({ start: 0, end: 0.5 });
    expect(setOut({ start: 0, end: 0.5 }, 0.1, 0.5, 25)).toEqual({ start: 0, end: 0.5 });
  });

  it('snaps to frames at 29.97 fps and to hundredths without a rate', () => {
    const snapped = setIn(range, 12, 100, 30000 / 1001);
    expect(snapped.start * (30000 / 1001)).toBeCloseTo(360, 6);
    expect(setIn(range, 12.004, 100)).toEqual({ start: 12, end: 15 });
    // One second at 29.97 fps is whole frames and never under a second.
    expect(length(setIn(range, 14.9, 100, 30000 / 1001))).toBeGreaterThanOrEqual(1 - 1e-9);
  });

  it('a handle moves by one frame, or by one second with Shift', () => {
    expect(moveHandle(range, 'start', 1, 'frame', 100, 25)).toEqual({ start: 10.04, end: 15 });
    expect(moveHandle(range, 'end', -1, 'frame', 100, 25)).toEqual({ start: 10, end: 14.96 });
    expect(moveHandle(range, 'end', 1, 'second', 100, 25)).toEqual({ start: 10, end: 16 });
    expect(moveHandle(range, 'start', -1, 'second', 100, 25)).toEqual({ start: 9, end: 15 });
    expect(moveHandle(range, 'start', 1, 'frame', 100)).toEqual({ start: 10.01, end: 15 });
    // Held at the limits: a handle pressed against the other end moves it on.
    expect(moveHandle({ start: 10, end: 11 }, 'end', -1, 'frame', 100, 25)).toEqual({
      start: 9.96,
      end: 10.96,
    });
  });
});

describe('the frames of a range', () => {
  it('are whole and the end is exclusive', () => {
    expect(frameRange({ start: 12.4, end: 17.4 }, 25)).toEqual({
      start_frame: 310,
      end_frame: 435,
    });
    expect(frameRange({ start: 0, end: 3.2 }, 29.97)).toEqual({ start_frame: 0, end_frame: 96 });
  });

  it('never reaches past the frames of the file, and ends after it starts', () => {
    expect(frameRange({ start: 146, end: 151.02 }, 25, 3775)).toEqual({
      start_frame: 3650,
      end_frame: 3775,
    });
    expect(frameRange({ start: 150.9, end: 150.9 }, 25, 3775)).toEqual({
      start_frame: 3773,
      end_frame: 3774,
    });
    expect(frameRange({ start: 400, end: 401 }, 25, 100)).toEqual({
      start_frame: 99,
      end_frame: 100,
    });
  });

  it('is none without a frame rate', () => {
    expect(frameRange({ start: 0, end: 5 }, 0)).toBeNull();
  });
});

describe('the label', () => {
  it('reads Section 0:12.4 – 0:17.4 · 5.0 s', () => {
    expect(sectionLabel({ start: 12.4, end: 17.4 })).toBe('Section 0:12.4 – 0:17.4 · 5.0 s');
    expect(sectionLabel({ start: 0, end: 60 })).toBe('Section 0:00.0 – 1:00.0 · 60.0 s');
  });

  it('counts hours and rounds to tenths', () => {
    expect(sectionTime(3723.46)).toBe('1:02:03.5');
    expect(sectionTime(59.96)).toBe('1:00.0');
    expect(sectionTime(-1)).toBe('0:00.0');
  });
});

describe('the estimate', () => {
  it('is the whole job’s share of the video', () => {
    expect(sectionEstimate(600, { start: 10, end: 20 }, 100)).toBe(60);
    expect(sectionEstimate(600, { start: 0, end: 100 }, 100)).toBe(600);
  });

  it('is absent without an estimate or a length', () => {
    expect(sectionEstimate(null, { start: 0, end: 5 }, 100)).toBeNull();
    expect(sectionEstimate(0, { start: 0, end: 5 }, 100)).toBeNull();
    expect(sectionEstimate(600, { start: 0, end: 5 }, 0)).toBeNull();
  });
});

describe('sameRange', () => {
  it('compares both ends, and none to none', () => {
    expect(sameRange({ start: 1, end: 2 }, { start: 1, end: 2 })).toBe(true);
    expect(sameRange({ start: 1, end: 2 }, { start: 1, end: 3 })).toBe(false);
    expect(sameRange(null, null)).toBe(true);
    expect(sameRange(null, { start: 1, end: 2 })).toBe(false);
  });
});

describe('the state of the bar', () => {
  const idle: SectionPhaseInput = {
    emptyReason: '',
    running: false,
    frame: 0,
    frames: 0,
    secondsLeft: null,
    failure: '',
    clip: false,
    stale: false,
    estimate: null,
  };

  it('is ready with the estimate, or without it', () => {
    expect(sectionPhase(idle)).toEqual({ kind: 'ready', seconds: null });
    expect(sectionPhase({ ...idle, estimate: 40 })).toEqual({ kind: 'ready', seconds: 40 });
  });

  it('runs with its frame and the time left when the engine knows one', () => {
    const running = { ...idle, running: true, frame: 34.7, frames: 125 };
    expect(sectionPhase(running)).toEqual({
      kind: 'running',
      frame: 34,
      frames: 125,
      seconds: null,
    });
    expect(sectionPhase({ ...running, secondsLeft: 20 })).toMatchObject({ seconds: 20 });
    expect(sectionPhase({ ...running, secondsLeft: 0 })).toMatchObject({ seconds: null });
  });

  it('shows a clip, stale or not, and a failure with its text', () => {
    expect(sectionPhase({ ...idle, clip: true })).toEqual({
      kind: 'done',
      stale: false,
      seconds: null,
    });
    expect(sectionPhase({ ...idle, clip: true, stale: true, estimate: 12 })).toEqual({
      kind: 'done',
      stale: true,
      seconds: 12,
    });
    expect(sectionPhase({ ...idle, failure: 'The section ends after the last frame.' })).toEqual({
      kind: 'failed',
      error: 'The section ends after the last frame.',
    });
  });

  it('a run that goes on wins, then nothing to run, then a failure, then a clip', () => {
    const all = {
      ...idle,
      running: true,
      emptyReason: 'Nothing to run.',
      failure: 'x',
      clip: true,
    };
    expect(sectionPhase(all).kind).toBe('running');
    expect(sectionPhase({ ...all, running: false }).kind).toBe('empty');
    expect(sectionPhase({ ...all, running: false, emptyReason: '' }).kind).toBe('failed');
    expect(sectionPhase({ ...all, running: false, emptyReason: '', failure: '' }).kind).toBe(
      'done',
    );
  });
});

describe('the clips of sections', () => {
  const row = (job: string, section = false) => ({ job_id: job, ...(section ? { section } : {}) });

  it('stay out of the normal results and are kept by video', () => {
    const histories = [
      { media_id: 'a', results: [row('1'), row('s1', true), row('2')], total_count: 3 },
      { media_id: 'b', results: [row('3')], total_count: 1 },
    ];
    const { normal, clips } = splitSections(histories);
    expect(normal[0].results.map((entry) => entry.job_id)).toEqual(['1', '2']);
    expect(normal[0].total_count).toBe(3);
    expect(normal[1]).toBe(histories[1]);
    expect(clips).toEqual({ a: [row('s1', true)] });
  });

  it('a video with only a clip has no normal result', () => {
    const { normal, clips } = splitSections([{ media_id: 'a', results: [row('s1', true)] }]);
    expect(normal[0].results).toEqual([]);
    expect(clips.a).toHaveLength(1);
  });
});

describe('W-20: sequence section frame mapping', () => {
  it('a section on a sequence maps to frame numbers', async () => {
    const mod = (await import('./videoSection')) as Record<string, unknown>;
    const sequenceFrameRange = mod.sequenceFrameRange as (
      range: { start: number; end: number },
      media: { fps: number; sequence_fps?: number | null; frame_count: number },
    ) => { start_frame: number; end_frame: number } | null;
    expect(typeof sequenceFrameRange).toBe('function');
    // Uses Source rate (sequence_fps) when set, falling back to fps, and clamps to frame_count.
    expect(
      sequenceFrameRange({ start: 2, end: 5 }, { fps: 24, sequence_fps: 30, frame_count: 240 }),
    ).toEqual({ start_frame: 60, end_frame: 150 });
    expect(
      sequenceFrameRange({ start: 2, end: 5 }, { fps: 24, sequence_fps: null, frame_count: 240 }),
    ).toEqual({ start_frame: 48, end_frame: 120 });
    expect(
      sequenceFrameRange({ start: 4, end: 9 }, { fps: 24, sequence_fps: 30, frame_count: 200 }),
    ).toEqual({ start_frame: 120, end_frame: 200 });
  });
});
