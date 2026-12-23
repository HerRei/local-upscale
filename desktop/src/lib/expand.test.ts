import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
  applyShape,
  atSideLimit,
  canSlide,
  clampSides,
  fieldRange,
  moveEdge,
  newSize,
  nudgeEdge,
  placePhoto,
  planPasses,
  readout,
  setField,
  shapeSize,
  shapeTooLarge,
  sideLimit,
  tooSmall,
  toRequest,
  withinCeiling,
  type Sides,
} from './expand';

const photo = { width: 4000, height: 3000 };
const none: Sides = { left: 0, top: 0, right: 0, bottom: 0 };

describe('limits and parity with the engine', () => {
  const cases = JSON.parse(
    fs.readFileSync(path.resolve(__dirname, '../../../tests/fixtures/expand-cases.json'), 'utf8'),
  ).cases as {
    photo: [number, number];
    sides: [number, number, number, number];
    valid: boolean;
    passes?: number[][];
  }[];
  for (const c of cases) {
    it(`${c.photo.join('x')} + ${c.sides.join(',')} is ${c.valid ? 'valid' : 'refused'}`, () => {
      const p = { width: c.photo[0], height: c.photo[1] };
      const sides = { left: c.sides[0], top: c.sides[1], right: c.sides[2], bottom: c.sides[3] };
      const clamped = clampSides(p, sides);
      const ok =
        !tooSmall(p) &&
        sides.left + sides.top + sides.right + sides.bottom > 0 &&
        JSON.stringify(clamped) === JSON.stringify(sides) &&
        withinCeiling(p, sides);
      expect(ok).toBe(c.valid);
      if (c.valid)
        expect(planPasses(p, sides).map((s) => [s.left, s.top, s.right, s.bottom])).toEqual(
          c.passes,
        );
    });
  }
});

describe('sides', () => {
  it('holds each side to half of the photo', () => {
    expect(sideLimit(photo, 'left')).toBe(2000);
    expect(sideLimit(photo, 'top')).toBe(1500);
    expect(clampSides(photo, { left: 9999, top: -5, right: 10, bottom: 1600 })).toEqual({
      left: 2000,
      top: 0,
      right: 10,
      bottom: 1500,
    });
  });
  it('drags a free edge alone and stops at the limit', () => {
    expect(moveEdge(photo, none, 'right', 700, 'free')).toEqual({ ...none, right: 700 });
    expect(moveEdge(photo, none, 'right', 99999, 'free').right).toBe(2000);
    expect(moveEdge(photo, { ...none, right: 700 }, 'right', -50, 'free').right).toBe(0);
  });
  it('arrow keys: outward adds 1 %, Shift 5 %, inward takes back, Home and End', () => {
    const one = nudgeEdge(photo, none, 'left', 'ArrowLeft', false);
    expect(one.left).toBe(40);
    expect(nudgeEdge(photo, none, 'left', 'ArrowLeft', true).left).toBe(200);
    expect(nudgeEdge(photo, one, 'left', 'ArrowRight', false).left).toBe(0);
    expect(nudgeEdge(photo, one, 'left', 'Home', false).left).toBe(0);
    expect(nudgeEdge(photo, one, 'left', 'End', false).left).toBe(2000);
    expect(readout(photo, one, 'left')).toEqual({ pixels: 40, percent: 1 });
  });
});

describe('shapes and fields', () => {
  it('a ratio is the smallest size that holds the photo', () => {
    expect(shapeSize(photo, '16:9')).toEqual({ width: 5333, height: 3000 });
    expect(shapeSize(photo, '1:1')).toEqual({ width: 4000, height: 4000 });
    expect(shapeSize(photo, 'free')).toBeNull();
  });
  it('lists a shape that needs more than half a side as too large', () => {
    expect(shapeTooLarge(photo, '16:9')).toBe(false);
    expect(shapeTooLarge(photo, '9:16')).toBe(true);
  });
  it('applying a shape centres the photo and adds up', () => {
    const sides = applyShape(photo, none, '16:9');
    expect(newSize(photo, sides)).toEqual({ width: 5333, height: 3000 });
    expect(Math.abs(sides.left - sides.right)).toBeLessThanOrEqual(1);
  });
  it('a typed value outside the range becomes the nearest allowed one', () => {
    expect(fieldRange(photo, 'width')).toEqual({ min: 4000, max: 8000 });
    expect(newSize(photo, setField(photo, none, 'width', 99999, 'free')).width).toBe(8000);
    expect(newSize(photo, setField(photo, none, 'width', 10, 'free')).width).toBe(4000);
  });
  it('with a locked shape the other field follows', () => {
    const sides = setField(photo, none, 'width', 6000, '4:3');
    expect(newSize(photo, sides)).toEqual({ width: 6000, height: 4500 });
  });
  it('dragging an edge in a locked shape keeps the ratio', () => {
    const start = applyShape(photo, none, '4:3');
    const sides = moveEdge(photo, start, 'right', 800, '4:3');
    const size = newSize(photo, sides);
    expect(Math.abs(size.width / size.height - 4 / 3)).toBeLessThan(0.01);
  });
});

describe('placing the photo', () => {
  const framed: Sides = { left: 300, top: 0, right: 300, bottom: 0 };
  it('slides inside the frame and keeps its size', () => {
    const moved = placePhoto(photo, framed, -200, 0);
    expect(moved).toEqual({ left: 100, top: 0, right: 500, bottom: 0 });
    expect(newSize(photo, moved)).toEqual(newSize(photo, framed));
  });
  it('snaps to the middle and stops at the frame', () => {
    expect(placePhoto(photo, framed, 3, 0, 1).left).toBe(300);
    expect(placePhoto(photo, framed, -9999, 0).left).toBe(0);
    expect(canSlide(photo, framed, 'x')).toBe(true);
    expect(canSlide(photo, framed, 'y')).toBe(false);
  });
});

describe('request', () => {
  it('is absent for nothing added', () => {
    expect(toRequest(none)).toBeUndefined();
    expect(toRequest({ ...none, top: 5 })).toEqual({ ...none, top: 5 });
  });
});

describe('the cap: half the photo per side, two passes', () => {
  it('reaches the cap in two passes on odd sizes, none over the other pass limit', () => {
    for (const width of [64, 99, 101, 103, 1003]) {
      const p = { width, height: 200 };
      const limit = sideLimit(p, 'left');
      const passes = planPasses(p, { left: limit, top: 0, right: limit, bottom: 0 });
      expect(passes.length).toBeLessThanOrEqual(2);
      expect(passes.reduce((sum, pass) => sum + pass.left, 0)).toBe(limit);
      expect(Math.max(...passes.map((pass) => pass.left))).toBeLessThanOrEqual(
        Math.ceil(limit / 2),
      );
    }
  });
  it('knows which sides sit at the cap', () => {
    const p = { width: 4000, height: 3000 };
    expect(atSideLimit(p, { left: 0, top: 0, right: 0, bottom: 0 })).toBe(false);
    expect(atSideLimit(p, { left: 1999, top: 0, right: 0, bottom: 0 })).toBe(false);
    expect(atSideLimit(p, { left: 2000, top: 0, right: 0, bottom: 0 })).toBe(true);
    expect(atSideLimit(p, { left: 0, top: 0, right: 0, bottom: 1500 })).toBe(true);
    expect(atSideLimit(p, { left: 0, top: 1500, right: 0, bottom: 0 })).toBe(true);
  });
});
