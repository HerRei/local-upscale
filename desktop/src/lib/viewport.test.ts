import { describe, expect, it } from 'vitest';

import {
  clampPan,
  comparisonGeometry,
  fitSize,
  panBounds,
  panSquareIntoView,
  pointerCenteredPan,
  squareOpeningZoom,
  zoomLimits,
} from './viewport';

describe('preview viewport', () => {
  it('enlarges a small image to use the available canvas', () => {
    expect(fitSize({ width: 1000, height: 700 }, { width: 64, height: 48 })).toEqual({
      width: 858.6666666666666,
      height: 644,
    });
  });

  it('preserves the image aspect ratio while fitting', () => {
    const fitted = fitSize({ width: 900, height: 700 }, { width: 4000, height: 2000 });
    expect(fitted).toEqual({ width: 844, height: 422 });
  });

  it('raises the zoom ceiling enough to reach source pixels for large media', () => {
    const limits = zoomLimits({ width: 12000, height: 8000 }, { width: 750, height: 500 });
    expect(limits.min).toBe(1);
    expect(limits.actual).toBe(16);
    expect(limits.max).toBe(32);

    const tiny = zoomLimits({ width: 640, height: 480 }, { width: 800, height: 600 });
    expect(tiny.min).toBe(0.8);
    expect(tiny.actual).toBe(0.8);
    expect(tiny.max).toBe(8);
  });

  it('keeps pointer-centered zoom bounded by the visible image', () => {
    const bounds = panBounds({ width: 800, height: 600 }, { width: 744, height: 558 }, 2);
    const centered = pointerCenteredPan({ x: 0, y: 0 }, { x: 200, y: 100 }, 1, 2, bounds);
    expect(centered).toEqual({ x: -200, y: -100 });
    expect(clampPan({ x: 9999, y: -9999 }, bounds)).toEqual({
      x: bounds.x,
      y: -bounds.y,
    });
  });

  it('keeps the comparison divider where it is on screen at every zoom', () => {
    const canvas = { width: 1000, height: 700 };
    const fitted = { width: 800, height: 400 };
    const fit = comparisonGeometry(canvas, fitted, 1, { x: 0, y: 0 }, 50);
    expect(fit).toMatchObject({ x: 500, percent: 50, top: 150, bottom: 550, handleY: 350 });
    expect(fit.imagePercent).toBe(50);
    expect(fit.enhancedPercent).toBe(50);

    // 8x zoom on the image's left edge: the divider has not moved, it now cuts
    // the image 500 of 6400 px from its left, and still splits the view.
    const left = comparisonGeometry(canvas, fitted, 8, { x: 2700, y: 0 }, 50);
    expect(left).toMatchObject({ x: 500, top: 0, bottom: 700, enhancedPercent: 50 });
    expect(left.imagePercent).toBeCloseTo((500 / 6400) * 100);
    // Panned to the right edge, the same screen position shows the right edge.
    const right = comparisonGeometry(canvas, fitted, 8, { x: -2700, y: 0 }, 50);
    expect(right.x).toBe(500);
    expect(right.imagePercent).toBeCloseTo(((5400 + 500) / 6400) * 100);
  });

  it('holds the comparison divider on the visible part of the image', () => {
    const canvas = { width: 1000, height: 700 };
    const fitted = { width: 800, height: 400 };
    // The canvas margin left of the fitted image is not part of the comparison.
    const edge = comparisonGeometry(canvas, fitted, 1, { x: 0, y: 0 }, 2);
    expect(edge).toMatchObject({ x: 100, percent: 10, imagePercent: 0, enhancedPercent: 100 });
    // Zoomed in 3x and panned fully down, the handle stays in the canvas middle.
    expect(comparisonGeometry(canvas, fitted, 3, { x: 0, y: 250 }, 50).handleY).toBe(350);
    // Only the image's bottom 250 px show: the handle stays on them, one radius up.
    const bottom = comparisonGeometry(canvas, fitted, 3, { x: 0, y: -700 }, 50);
    expect(bottom).toMatchObject({ top: 0, bottom: 250, handleY: 231 });
  });

  it('opening the square never zooms in', () => {
    const photo = { width: 1600, height: 1067 };
    const fitted = { width: 708, height: 472 };
    // At Fit (100 %), the 384 px square is ~170 screen px (< 240 px): stays at 100 %, never jumps to 226 %.
    expect(squareOpeningZoom(photo, fitted, 384, 1)).toBe(1);
    // Already zoomed in so the square is >= 240 screen px (340 px at 200 %): zoom stays.
    expect(squareOpeningZoom(photo, fitted, 384, 2)).toBe(2);
    // Exactly at the 240 px threshold: zoom stays.
    const exact240Zoom = (240 * photo.width) / (384 * fitted.width);
    expect(squareOpeningZoom(photo, fitted, 384, exact240Zoom)).toBeCloseTo(exact240Zoom, 6);
    // Large 24 MP photo zoomed to 300 % where the square is still < 240 px (~147 px): goes to 100 % (1), never zooms in.
    const big = { width: 6000, height: 4000 };
    const bigFitted = { width: 768, height: 512 };
    expect(squareOpeningZoom(big, bigFitted, 384, 3)).toBe(1);
    expect(squareOpeningZoom(big, bigFitted, 384, 1)).toBe(1);
    // Zoomed in far enough on 24 MP so the square is >= 240 px (~295 px at 600 %): zoom stays.
    expect(squareOpeningZoom(big, bigFitted, 384, 6)).toBe(6);
    // Small photo viewed below Fit (e.g. 0.5): never zooms in even when the square is under 240 px.
    expect(
      squareOpeningZoom({ width: 200, height: 200 }, { width: 400, height: 400 }, 200, 0.5),
    ).toBe(0.5);
  });

  it('the square and its pill are scrolled into view', () => {
    const image = { width: 1600, height: 1067 };
    const canvas = { width: 800, height: 600 };
    const fitted = { width: 744, height: 496 };
    const pillHeight = 32;
    const pillWidth = 340;
    const margin = 12;

    // Zoomed to 2x with the square at the top-right corner of the photo, currently off-screen.
    const topRight = { x: 1216, y: 0, width: 384, height: 384 };
    const pan = panSquareIntoView({
      region: topRight,
      image,
      fitted,
      zoom: 2,
      canvas,
      pan: { x: 0, y: 0 },
      pillHeight,
      pillWidth,
      margin,
    });
    const scaledW = fitted.width * 2;
    const scaledH = fitted.height * 2;
    const left = canvas.width / 2 + pan.x + (topRight.x / image.width - 0.5) * scaledW;
    const right = left + (topRight.width / image.width) * scaledW;
    const top = canvas.height / 2 + pan.y + (topRight.y / image.height - 0.5) * scaledH;
    const bottom = top + (topRight.height / image.height) * scaledH;
    const centerX = (left + right) / 2;

    expect(left).toBeGreaterThanOrEqual(margin - 0.5);
    expect(right).toBeLessThanOrEqual(canvas.width - margin + 0.5);
    expect(top - pillHeight).toBeGreaterThanOrEqual(margin - 0.5);
    expect(bottom).toBeLessThanOrEqual(canvas.height - margin + 0.5);
    expect(centerX - pillWidth / 2).toBeGreaterThanOrEqual(margin - 0.5);
    expect(centerX + pillWidth / 2).toBeLessThanOrEqual(canvas.width - margin + 0.5);

    // Bottom-left corner at 2x also keeps 12 px clearance at the bottom and left edges.
    const bottomLeft = { x: 0, y: 672, width: 384, height: 384 };
    const panBL = panSquareIntoView({
      region: bottomLeft,
      image,
      fitted,
      zoom: 2,
      canvas,
      pan: { x: 0, y: 0 },
      pillHeight,
      pillWidth,
      margin,
    });
    const blLeft = canvas.width / 2 + panBL.x + (bottomLeft.x / image.width - 0.5) * scaledW;
    const blTop = canvas.height / 2 + panBL.y + (bottomLeft.y / image.height - 0.5) * scaledH;
    const blBottom = blTop + (bottomLeft.height / image.height) * scaledH;
    expect(blLeft).toBeGreaterThanOrEqual(margin - 0.5);
    expect(blBottom).toBeLessThanOrEqual(canvas.height - margin + 0.5);
  });
});
