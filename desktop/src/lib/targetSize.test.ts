import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  describeTarget,
  MAX_EDGE,
  planTarget,
  sizeNumber,
  targetBox,
  targetLabel,
  targetNameSuffix,
  targetOnlyResizes,
  targetScaleUsed,
  type TargetBox,
} from './targetSize';
import type { TargetSizeSetting } from './types';

interface Case {
  id: string;
  box: TargetBox;
  source: [number, number];
  size?: [number, number];
  mode?: 'resample' | 'model';
  model_scale?: number;
  error?: boolean;
}

// The fixture the engine (Python) and the host (Rust) assert too.
const FIXTURE = JSON.parse(
  fs.readFileSync(
    path.resolve(__dirname, '../../../tests/fixtures/target-size-cases.json'),
    'utf8',
  ),
) as { resolve: Case[] };

const longEdge = (pixels: number): TargetSizeSetting => ({ kind: 'long_edge', pixels });
const print = (
  width: number,
  height: number,
  unit: 'cm' | 'in',
  ppi: number | null,
): TargetSizeSetting => ({ kind: 'print', width, height, unit, ppi });

describe('a box resolves to the shared fixture sizes', () => {
  expect(FIXTURE.resolve.length).toBeGreaterThanOrEqual(20);
  for (const entry of FIXTURE.resolve) {
    it(entry.id, () => {
      const plan = planTarget(entry.box, entry.source[0], entry.source[1]);
      if (entry.error) {
        expect(typeof plan).toBe('string');
        return;
      }
      if (typeof plan === 'string') throw new Error(plan);
      expect([plan.width, plan.height]).toEqual(entry.size);
      expect(plan.resampleOnly ? 'resample' : 'model').toBe(entry.mode);
      expect(plan.modelScale).toBe(entry.model_scale);
    });
  }
});

describe('targetBox', () => {
  it('makes the three pixel boxes', () => {
    expect(targetBox(longEdge(3000))).toEqual({ max_width: 3000, max_height: 3000 });
    expect(targetBox({ kind: 'width', pixels: 3000 })).toEqual({
      max_width: 3000,
      max_height: null,
    });
    expect(targetBox({ kind: 'height', pixels: 2000 })).toEqual({
      max_width: null,
      max_height: 2000,
    });
  });

  it('turns a print size into pixels at its PPI and follows the photo', () => {
    expect(targetBox(print(30, 20, 'cm', 300))).toEqual({
      max_width: 3543,
      max_height: 2362,
      match_orientation: true,
    });
    expect(targetBox(print(10, 8, 'in', 300))).toEqual({
      max_width: 3000,
      max_height: 2400,
      match_orientation: true,
    });
    const box = targetBox(print(30, 20, 'cm', 300));
    if (typeof box === 'string') throw new Error(box);
    const plan = planTarget(box, 4000, 6000);
    if (typeof plan === 'string') throw new Error(plan);
    expect([plan.width, plan.height]).toEqual([2362, 3543]);
  });

  it('refuses what cannot be made, with a reason', () => {
    for (const bad of [
      longEdge(0),
      longEdge(MAX_EDGE + 1),
      longEdge(1.5),
      { kind: 'diagonal', pixels: 100 } as unknown as TargetSizeSetting,
      print(30, 20, 'cm', null),
      print(30, 20, 'cm', 0),
      print(30, 20, 'cm', 2401),
      print(30, 20, 'mm' as 'cm', 300),
      print(0, 20, 'cm', 300),
      print(Number.NaN, 20, 'cm', 300),
      print(-3, 20, 'cm', 300),
      print(1000, 20, 'in', 300),
      { ...longEdge(3000), ppi: 0 },
    ]) {
      expect(typeof targetBox(bad), JSON.stringify(bad)).toBe('string');
    }
    expect(typeof targetBox({ ...longEdge(3000), ppi: 300 })).toBe('object');
  });
});

describe('the words for a target', () => {
  it('describes the setting and names the file', () => {
    expect(describeTarget(longEdge(3000))).toBe('3000 px');
    expect(describeTarget({ kind: 'width', pixels: 3000 })).toBe('3000 px wide');
    expect(describeTarget({ kind: 'height', pixels: 2000 })).toBe('2000 px high');
    expect(describeTarget(print(20, 30.5, 'cm', 300))).toBe('20 × 30.5 cm at 300 PPI');
    expect(targetNameSuffix(longEdge(3000))).toBe('_3000px');
    expect(targetNameSuffix({ kind: 'width', pixels: 3000 })).toBe('_w3000px');
    expect(targetNameSuffix({ kind: 'height', pixels: 2000 })).toBe('_h2000px');
    expect(targetNameSuffix(print(20, 30, 'cm', 300))).toBe('_20x30cm');
    expect(targetNameSuffix(print(8, 10, 'in', 300))).toBe('_8x10in');
    expect(sizeNumber(20)).toBe('20');
    expect(sizeNumber(20.5)).toBe('20.5');
    expect(sizeNumber(3.2)).toBe('3.2');
  });

  it('shows the scale one photo gets, or the target alone', () => {
    expect(targetLabel(longEdge(3000))).toBe('Upscale to 3000 px');
    expect(targetLabel(longEdge(3000), [[1000, 667]])).toBe('Upscale ×3 to 3000 × 2001 px');
    expect(targetLabel(longEdge(3000), [[1000, 750]])).toBe('Upscale ×3 to 3000 × 2250 px');
    expect(targetLabel(longEdge(3200), [[1000, 750]])).toBe('Upscale ×3.2 to 3200 × 2400 px');
    expect(targetLabel(longEdge(3000), [[4000, 3000]])).toBe('Resize to 3000 × 2250 px');
    // Several photos have several scales: the row names the target only.
    expect(
      targetLabel(longEdge(3000), [
        [1000, 750],
        [4000, 3000],
      ]),
    ).toBe('Upscale to 3000 px');
    // A target that cannot be made for the photo falls back to the words.
    expect(targetLabel(longEdge(3000), [[100, 100]])).toBe('Upscale to 3000 px');
  });

  it('names a small enlargement a resize: no model runs under 5 % more', () => {
    expect(targetLabel(longEdge(4001), [[4000, 3000]])).toBe('Resize to 4001 × 3001 px');
    expect(targetLabel(longEdge(4199), [[4000, 3000]])).toBe('Resize to 4199 × 3149 px');
    expect(targetLabel(longEdge(4200), [[4000, 3000]])).toBe('Upscale ×1.05 to 4200 × 3150 px');
    expect(targetOnlyResizes(longEdge(4199), [[4000, 3000]])).toBe(true);
    expect(targetOnlyResizes(longEdge(4200), [[4000, 3000]])).toBe(false);
    const box = targetBox(longEdge(4100));
    if (typeof box === 'string') throw new Error(box);
    const plan = planTarget(box, 4000, 3000);
    if (typeof plan === 'string') throw new Error(plan);
    expect(targetScaleUsed(plan, 4)).toEqual({ enlargedBy: 1, resize: 'up' });
  });

  it('needs no model only when no photo is enlarged', () => {
    expect(targetOnlyResizes(longEdge(3000), [[4000, 3000]])).toBe(true);
    expect(targetOnlyResizes(longEdge(4000), [[4000, 3000]])).toBe(true);
    expect(
      targetOnlyResizes(longEdge(3000), [
        [4000, 3000],
        [1000, 750],
      ]),
    ).toBe(false);
    expect(targetOnlyResizes(longEdge(3000), [])).toBe(false);
    expect(targetOnlyResizes(longEdge(0), [[4000, 3000]])).toBe(false);
  });

  it('says what the model does and what the resize does after it', () => {
    const plan = (width: number, height: number, pixels: number) => {
      const box = targetBox(longEdge(pixels));
      if (typeof box === 'string') throw new Error(box);
      const result = planTarget(box, width, height);
      if (typeof result === 'string') throw new Error(result);
      return result;
    };
    // x3 from a x4 model is resized down; from a x2 model, up; x4 from x4 needs no resize.
    expect(targetScaleUsed(plan(1000, 750, 3000), 4)).toEqual({ enlargedBy: 4, resize: 'down' });
    expect(targetScaleUsed(plan(1000, 750, 3000), 2)).toEqual({ enlargedBy: 2, resize: 'up' });
    expect(targetScaleUsed(plan(1000, 750, 4000), 4)).toEqual({ enlargedBy: 4, resize: 'none' });
    expect(targetScaleUsed(plan(4000, 3000, 1000), 4)).toEqual({ enlargedBy: 1, resize: 'down' });
  });
});
