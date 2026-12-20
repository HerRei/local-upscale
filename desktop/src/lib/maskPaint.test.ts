import { describe, expect, it } from 'vitest';
import {
  addPoint,
  areaTip,
  brushLimits,
  brushModes,
  commit,
  defaultBrushSize,
  EDIT_MASK_STEP,
  editMaskTip,
  emptyHistory,
  inverted,
  MAX_NUMBERS,
  MAX_STROKES,
  paintBounds,
  paintKey,
  paintMarks,
  lastPaintCentre,
  redo,
  removeTip,
  repairTip,
  roomFor,
  stepBrush,
  stepMarks,
  strokeMode,
  strokePath,
  takesArea,
  targetName,
  targetStep,
  textTip,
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

  const SHORTCUTS = '\n\nB paint · E erase · [ ] brush size · hold M: hide paint';

  it('the Dust & scratches tip names MI-GAN and its download only with the fill model', () => {
    expect(repairTip(false, '')).toBe(
      `Paint over each speck, scratch or spot; it fills from the pixels beside it. Wide marks and marks over fine detail smear.${SHORTCUTS}`,
    );
    expect(repairTip(false, '')).not.toContain('MI-GAN');
    expect(repairTip(true, '28 MB')).toContain('Wide marks are filled by MI-GAN');
    expect(repairTip(true, '28 MB')).toContain(` The first start downloads 28 MB.${SHORTCUTS}`);
    expect(repairTip(true, '')).not.toContain('downloads');
  });

  it('the Remove objects tip names the download only while MI-GAN is missing', () => {
    expect(removeTip('')).toBe(
      `Paint slightly past what should go, shadow included. Larger objects are filled by MI-GAN; detailed backgrounds can look invented. Generative is for small objects: up to 15 % of the photo each.${SHORTCUTS}`,
    );
    expect(removeTip('28 MB')).toContain(` The first start downloads 28 MB.${SHORTCUTS}`);
    expect(removeTip('', 0.159)).toContain(
      ' Generative is for small objects: up to 15 % of the photo each.',
    );
    expect(removeTip('', 0)).not.toContain('Generative');
  });

  it('every paint tip ends with the shortcut line as its own paragraph', () => {
    for (const tip of [repairTip(false, ''), removeTip(''), areaTip('Noise'), editMaskTip()]) {
      expect(tip.split('\n\n')).toHaveLength(2);
      expect(tip.endsWith(SHORTCUTS)).toBe(true);
    }
  });

  it('the centre is the middle of the last paint stroke and ignores erase strokes', () => {
    expect(lastPaintCentre([])).toBeNull();
    expect(lastPaintCentre([stroke('erase', [100, 100, 200, 200])])).toBeNull();
    expect(
      lastPaintCentre([
        stroke('paint', [10, 10]),
        stroke('paint', [100, 200, 300, 260, 220, 400]),
        stroke('erase', [900, 900, 1000, 1000]),
      ]),
    ).toEqual({ x: 200, y: 300 });
  });
});

describe('the area of a step', () => {
  it('a step takes an area when it takes a mask without needing one or editing a detection', () => {
    for (const step of ['noise', 'blur', 'jpeg', 'lowlight', 'dehalo', 'sharpen', 'grain']) {
      expect(takesArea(step), step).toBe(true);
    }
    // Dust & scratches and Remove objects have their own paint, Text's mask edits its detection.
    // Colour is left out of 0.7.0 (open question 3), though the engine lets it take a mask.
    for (const step of [
      'colour',
      'repair',
      'remove',
      'text',
      'upscale',
      'stabilise',
      'deflicker',
      EDIT_MASK_STEP,
      'nope',
    ]) {
      expect(takesArea(step), step).toBe(false);
    }
  });

  // What the strokes paint at a point, applied in order: a point is painted while its last stroke
  // that reaches it paints.
  const paints = (strokes: readonly RepairStroke[], x: number, y: number): boolean => {
    let on = false;
    for (const stroke of strokes) {
      const pairs: [number, number][] = [];
      for (let i = 0; i + 1 < stroke.points.length; i += 2)
        pairs.push([stroke.points[i], stroke.points[i + 1]]);
      if (pairs.length === 1) pairs.push(pairs[0]);
      const reaches = pairs.slice(1).some(([x1, y1], i) => {
        const [x0, y0] = pairs[i];
        const length2 = (x1 - x0) ** 2 + (y1 - y0) ** 2;
        const t =
          length2 === 0
            ? 0
            : Math.max(0, Math.min(1, ((x - x0) * (x1 - x0) + (y - y0) * (y1 - y0)) / length2));
        return Math.hypot(x - (x0 + t * (x1 - x0)), y - (y0 + t * (y1 - y0))) <= stroke.size / 2;
      });
      if (reaches) on = stroke.mode === 'paint';
    }
    return on;
  };
  const photo = { width: 400, height: 300 };
  const samples: [number, number][] = [];
  for (let x = 0; x <= 400; x += 25) for (let y = 0; y <= 300; y += 25) samples.push([x, y]);

  it('Invert paints everywhere the old strokes did not, as one list', () => {
    const old = [stroke('paint', [100, 100, 200, 100]), stroke('erase', [150, 100])];
    const flipped = inverted(old, photo)!;
    // One paint stroke covering the photo comes first, then the old ones with the modes swapped.
    expect(flipped[0].mode).toBe('paint');
    expect(flipped.slice(1).map((entry) => entry.mode)).toEqual(['erase', 'paint']);
    expect(flipped.slice(1).map((entry) => entry.points)).toEqual(old.map((entry) => entry.points));
    for (const [x, y] of samples) {
      expect(paints(flipped, x, y), `${x},${y}`).toBe(!paints(old, x, y));
    }
  });

  it('the covering stroke reaches every corner, also on a photo taller than the brush can be', () => {
    const tall = { width: 300, height: 3000 };
    const flipped = inverted([], tall)!;
    expect(flipped).toHaveLength(1);
    expect(flipped[0].size).toBeLessThanOrEqual(1024);
    for (const [x, y] of [
      [0, 0],
      [300, 0],
      [0, 3000],
      [300, 3000],
      [150, 1500],
      [299, 1024],
      [1, 2047],
    ]) {
      expect(paints(flipped, x, y), `${x},${y}`).toBe(true);
    }
  });

  it('inverting an empty list paints the whole photo, and inverting twice paints the same pixels', () => {
    const old = [stroke('paint', [60, 60, 240, 200]), stroke('erase', [150, 130])];
    const twice = inverted(inverted(old, photo)!, photo)!;
    for (const [x, y] of samples) {
      expect(paints(twice, x, y), `${x},${y}`).toBe(paints(old, x, y));
    }
    expect(samples.every(([x, y]) => paints(inverted([], photo)!, x, y))).toBe(true);
  });

  it('inverting twice strips the synthetic cover stroke instead of stacking cover pairs', () => {
    const fine: RepairStroke[] = [{ mode: 'paint', size: 20, points: [100, 100, 200, 100] }];
    const once = inverted(fine, photo)!;
    const twice = inverted(once, photo)!;
    expect(twice).toEqual(fine);
    expect(inverted(inverted([], photo)!, photo)).toEqual([]);
  });

  it('keeps every point inside the photo and to one decimal', () => {
    const flipped = inverted([], { width: 333, height: 1777 })!;
    for (const value of flipped[0].points) expect(Math.round(value * 10) / 10).toBe(value);
    for (let i = 0; i < flipped[0].points.length; i += 2) {
      expect(flipped[0].points[i]).toBeGreaterThanOrEqual(0);
      expect(flipped[0].points[i]).toBeLessThanOrEqual(333);
      expect(flipped[0].points[i + 1]).toBeLessThanOrEqual(1777);
    }
  });

  it('is refused (null) when the host could not take the list', () => {
    const full = Array.from({ length: MAX_STROKES }, () => stroke('paint'));
    expect(inverted(full, photo)).toBeNull();
    expect(inverted([stroke('paint', Array(MAX_NUMBERS).fill(1))], photo)).toBeNull();
  });

  it("the area bar's tip names the row", () => {
    expect(areaTip('Noise')).toBe(
      'Paint where Noise applies; the rest of the photo stays untouched. With no paint, Noise runs everywhere.\n\nB paint · E erase · [ ] brush size · hold M: hide paint',
    );
  });

  it('the text target reads and writes strokes under text, with Text/Not text/Erase and Alt', () => {
    const textTarget: PaintTarget = { kind: 'text' };
    expect(targetStep(textTarget)).toBe('text');
    expect(targetName(textTarget)).toBe('Text');
    expect(paintKey(textTarget, 'a')).not.toBe(paintKey({ kind: 'repair' }, 'a'));
    expect(defaultBrushSize(textTarget, big)).toBe(96);
    expect(defaultBrushSize(textTarget, { width: 400, height: 30_000 })).toBe(256);
    expect(stepMarks('text', [stroke('paint'), stroke('exclude'), stroke('erase')])).toBe(2);

    expect(brushModes(textTarget, false).map((m) => m.label)).toEqual([
      'Text',
      'Not text',
      'Erase',
    ]);
    expect(brushModes(textTarget, true)[1].title).toContain('Option');
    expect(brushModes({ kind: 'repair' }).map((m) => m.label)).toEqual(['Paint', 'Erase']);

    expect(strokeMode('paint', false)).toBe('paint');
    expect(strokeMode('paint', true)).toBe('exclude');
    expect(strokeMode('exclude', true)).toBe('paint');
    expect(strokeMode('erase', true)).toBe('erase');
    expect(strokeMode('paint', true, false)).toBe('erase');

    expect(textTip(false, false)).toContain('hold Alt to mark false matches as Not text');
    expect(textTip(false, false)).not.toContain('Careful, Normal, and Thorough');
    expect(textTip(true, true)).toContain('hold Option to mark false matches as Not text');
    expect(textTip(true, true)).toContain('Careful, Normal, and Thorough');
  });

  it('gives the edit mask target a medium brush by default and clamps painted bounds', () => {
    expect(defaultBrushSize({ kind: 'area', step: EDIT_MASK_STEP, label: 'Edit' }, big)).toBe(96);
    expect(paintBounds([], small)).toBeNull();
    expect(paintBounds([stroke('erase', [100, 100])], small)).toBeNull();
    expect(paintBounds([stroke('paint', [-50, 100])], small)).toBeNull();
    expect(paintBounds([{ mode: 'paint', size: 40, points: [10, 20, 795, 595] }], small)).toEqual({
      left: 0,
      top: 0,
      right: 800,
      bottom: 600,
      inverted: false,
    });
    const inv = inverted([{ mode: 'paint', size: 20, points: [100, 100, 120, 120] }], small)!;
    expect(paintBounds(inv, small)).toEqual({
      left: 0,
      top: 0,
      right: 800,
      bottom: 600,
      inverted: true,
    });
  });
});
