import { describe, expect, it } from 'vitest';
import {
  answerTextSearch,
  emptyTextLines,
  failTextSearch,
  keptTextLines,
  linePath,
  linesText,
  regionStroke,
  stampCountsText,
  startTextSearch,
  textSearchState,
} from './textLines';

const RESULT_A = {
  lines: [
    [10, 20, 90, 20, 90, 38, 10, 38],
    [12, 50, 80, 50, 80, 68, 12, 68],
  ],
  width: 200,
  height: 150,
};

describe('textLines', () => {
  it('12 lines, 1 line, No text found', () => {
    expect(linesText(12)).toBe('12 lines');
    expect(linesText(1)).toBe('1 line');
    expect(linesText(0)).toBe('No text found');
  });

  it('Stopped. returns to idle without an error', () => {
    let store = emptyTextLines();
    store = startTextSearch(store, 'm1', 0.5);
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'searching' });

    store = failTextSearch(store, 'm1', 0.5, 'Stopped.');
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'idle' });

    store = startTextSearch(store, 'm1', 0.5);
    store = failTextSearch(store, 'm1', 0.5, 'The text detector could not be installed.');
    expect(textSearchState(store, 'm1', 0.5)).toEqual({
      status: 'failed',
      message: 'The text detector could not be installed.',
    });
  });

  it('an answer for another photo does not change the selected one', () => {
    let store = emptyTextLines();
    store = startTextSearch(store, 'm1', 0.5);
    store = answerTextSearch(store, 'm2', 0.5, RESULT_A);
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'searching' });
    expect(textSearchState(store, 'm2', 0.5)).toEqual({ status: 'found', result: RESULT_A });
  });

  it('a kept answer is found without a new request', () => {
    let store = emptyTextLines();
    store = answerTextSearch(store, 'm1', 0.5, RESULT_A);
    expect(keptTextLines(store, 'm1', 0.5)).toEqual(RESULT_A);
    expect(keptTextLines(store, 'm1', 0.75)).toBeUndefined();
    store = startTextSearch(store, 'm1', 0.5);
    expect(textSearchState(store, 'm1', 0.5)).toEqual({ status: 'found', result: RESULT_A });
  });

  it('the outline closes on its first corner', () => {
    expect(linePath([10, 20, 90, 20, 90, 38, 10, 38])).toBe('M10 20 L90 20 90 38 10 38 Z');
    expect(linePath([10, 20])).toBe('');
  });

  it("a region's stroke covers its outline plus the margin", () => {
    const region = { kind: 'date' as const, corners: [120, 920, 280, 920, 280, 960, 120, 960] };
    const stroke = regionStroke(region);
    expect(stroke).not.toBeNull();
    expect(stroke!.mode).toBe('paint');
    // 6% of height (40) is 2.4 px: grown box is [117.6, 917.6]..[282.4, 962.4].
    const margin = 40 * 0.06;
    const radius = stroke!.size / 2;
    const covers = (x: number, y: number): boolean => {
      const pts = stroke!.points;
      for (let i = 0; i + 3 < pts.length; i += 2) {
        const x0 = pts[i];
        const y0 = pts[i + 1];
        const x1 = pts[i + 2];
        const y1 = pts[i + 3];
        const dx = x1 - x0;
        const dy = y1 - y0;
        const len2 = dx * dx + dy * dy;
        const t = len2 === 0 ? 0 : Math.max(0, Math.min(1, ((x - x0) * dx + (y - y0) * dy) / len2));
        if (Math.hypot(x - (x0 + t * dx), y - (y0 + t * dy)) <= radius + 1e-6) return true;
      }
      return false;
    };
    // Every original corner, every grown corner, and the centre are covered by the stroke.
    for (const [x, y] of [
      [120, 920],
      [280, 920],
      [280, 960],
      [120, 960],
      [120 - margin, 920 - margin],
      [280 + margin, 920 - margin],
      [280 + margin, 960 + margin],
      [120 - margin, 960 + margin],
      [200, 940],
    ]) {
      expect(covers(x, y)).toBe(true);
    }
    expect(stampCountsText([region])).toBe('1 date stamp');
    expect(
      stampCountsText([
        region,
        { kind: 'text', corners: [0, 0, 10, 0, 10, 10, 0, 10] },
        { kind: 'text', corners: [0, 20, 10, 20, 10, 30, 0, 30] },
        { kind: 'text', corners: [0, 40, 10, 40, 10, 50, 0, 50] },
      ]),
    ).toBe('1 date stamp · 3 lines of text');
    expect(stampCountsText([])).toBe('Nothing found');
  });
});
