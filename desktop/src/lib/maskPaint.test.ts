import { describe, expect, it } from 'vitest';
import {
  addPoint,
  brushLimits,
  commit,
  emptyHistory,
  MAX_NUMBERS,
  MAX_STROKES,
  paintKey,
  paintMarks,
  removeTip,
  repairTip,
  targetName,
  targetStep,
  redo,
  roomFor,
  stepBrush,
  strokePath,
  undo,
  type PaintTarget,
  type RepairStroke,
} from './maskPaint';

const big = { width: 6000, height: 4000 };
const small = { width: 800, height: 600 };
const stroke = (mode: RepairStroke['mode'], points: number[] = [10, 10]): RepairStroke => ({
  mode,
  size: 12,
  points,
});

describe('paint', () => {
  it('brushLimits follows the longer side', () => {
    expect(brushLimits(big)).toEqual({ min: 2, max: 300, first: 24 });
    expect(brushLimits(small)).toEqual({ min: 2, max: 40, first: 4 });
    expect(brushLimits({ width: 400, height: 30_000 })).toEqual({ min: 2, max: 400, first: 64 });
  });

  it('stepBrush divides and multiplies by 1.25 and stays inside the limits', () => {
    expect(stepBrush(24, ']', big)).toBe(30);
    expect(stepBrush(30, '[', big)).toBe(24);
    expect(stepBrush(2, '[', big)).toBe(2);
    expect(stepBrush(290, ']', big)).toBe(300);
    let size = 4;
    for (let press = 0; press < 40; press += 1) size = stepBrush(size, ']', small);
    expect(size).toBe(40);
    for (let press = 0; press < 40; press += 1) size = stepBrush(size, '[', small);
    expect(size).toBe(2);
  });

  it('addPoint drops a point closer than an eighth of the brush, rounds and holds it to the picture', () => {
    const start = addPoint({ mode: 'paint', size: 16, points: [] }, 10.04, 20.06, small);
    expect(start.points).toEqual([10, 20.1]);
    expect(addPoint(start, 11.5, 20.1, small)).toBe(start);
    expect(addPoint(start, 12, 20.1, small).points).toEqual([10, 20.1, 12, 20.1]);
    expect(addPoint(start, -40, 900, small).points).toEqual([10, 20.1, 0, 600]);
    expect(addPoint({ mode: 'paint', size: 16, points: [] }, 812.3, -3, small).points).toEqual([
      800, 0,
    ]);
  });

  it('strokePath of one point is a line of no length', () => {
    expect(strokePath(stroke('paint', [20, 20]))).toBe('M20 20 L20 20');
    expect(strokePath(stroke('paint', [1, 2, 3.5, 4, 5, 6]))).toBe('M1 2 L3.5 4 5 6');
    expect(strokePath(stroke('paint', []))).toBe('');
  });

  it('paintMarks counts the paint strokes only', () => {
    expect(paintMarks([])).toBe(0);
    expect(paintMarks([stroke('paint'), stroke('erase'), stroke('paint')])).toBe(2);
  });

  it('roomFor keeps to the host limits', () => {
    expect(roomFor([], stroke('paint'))).toBe(true);
    const full = Array.from({ length: MAX_STROKES }, () => stroke('paint'));
    expect(roomFor(full, stroke('paint'))).toBe(false);
    const long = stroke(
      'paint',
      Array.from({ length: MAX_NUMBERS - 2 }, () => 1),
    );
    expect(roomFor([long], stroke('paint'))).toBe(true);
    expect(roomFor([long], stroke('paint', [1, 1, 2, 2]))).toBe(false);
  });

  it('commit, undo and redo: a new stroke empties redo and Clear is one step', () => {
    const a = stroke('paint', [1, 1]);
    const b = stroke('erase', [2, 2]);
    let history = emptyHistory();
    expect(undo(history)).toBe(history);
    expect(redo(history)).toBe(history);
    history = commit(history, [a]);
    history = commit(history, [a, b]);
    expect(history.strokes).toEqual([a, b]);
    history = undo(history);
    expect(history.strokes).toEqual([a]);
    expect(history.undone).toEqual([[a, b]]);
    history = redo(history);
    expect(history.strokes).toEqual([a, b]);
    history = undo(history);
    history = commit(history, [a, a]);
    expect(history.undone).toEqual([]);
    expect(redo(history)).toBe(history);
    history = commit(history, []);
    expect(history.strokes).toEqual([]);
    history = undo(history);
    expect(history.strokes).toEqual([a, a]);
    history = undo(history);
    history = undo(history);
    history = undo(history);
    expect(history.strokes).toEqual([]);
    expect(history.past).toEqual([]);
  });
});

describe('paint targets', () => {
  const area: PaintTarget = { kind: 'area', step: 'noise', label: 'Noise' };

  it('the step is the id the host keeps the strokes under', () => {
    expect(targetStep({ kind: 'repair' })).toBe('repair');
    expect(targetStep({ kind: 'remove' })).toBe('remove');
    expect(targetStep(area)).toBe('noise');
  });

  it("the bar's name is the target's", () => {
    expect(targetName({ kind: 'repair' })).toBe('Dust & scratches');
    expect(targetName({ kind: 'remove' })).toBe('Remove objects');
    expect(targetName(area)).toBe('Noise: area');
  });

  it('each target keeps its own paint of a photo', () => {
    expect(paintKey({ kind: 'repair' }, 'a')).not.toBe(paintKey({ kind: 'remove' }, 'a'));
    expect(paintKey(area, 'a')).not.toBe(paintKey({ kind: 'repair' }, 'a'));
    expect(paintKey(area, 'a')).not.toBe(paintKey(area, 'b'));
    expect(paintKey({ kind: 'repair' }, 'a')).toBe(paintKey({ kind: 'repair' }, 'a'));
  });

  it('the Dust & scratches tip is what the bar said before', () => {
    expect(repairTip(false, '')).toContain('This works for small marks on even areas');
    expect(repairTip(false, '')).not.toContain('MI-GAN');
    expect(repairTip(true, '28 MB')).toContain('a small model, MI-GAN');
    expect(repairTip(true, '28 MB')).toContain(' The first start downloads 28 MB.');
    expect(repairTip(true, '')).not.toContain('downloads');
  });

  it('the Remove objects tip is the spec’s and names the download only while MI-GAN is missing', () => {
    expect(removeTip('')).toBe(
      'Paint over everything that should go, a little beyond its edge and including its shadow. When you start, LocalSR fills each painted place from what is around it, before the other fixes and the upscale. Automatic fills thin things such as cables from the photo itself and thicker ones with a model. A large object in front of a detailed background can come out blurred or invented: look at the result. Zoom in with the wheel; hold Space and drag to move the picture. B paints, E erases, [ and ] change the brush, and holding M hides the paint. Each photo keeps its own paint, and a photo without paint is left as it is.',
    );
    expect(removeTip('28 MB')).toMatch(/ The first start downloads 28 MB\.$/);
  });
});
