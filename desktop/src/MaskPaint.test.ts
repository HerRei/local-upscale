// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { afterEach, describe, expect, it } from 'vitest';
import MaskPaint from './MaskPaint.svelte';
import type { RepairStroke } from './lib/maskPaint';

afterEach(cleanup);

const FOUND = 'data:image/png;base64,AAAA';

function props(extra: Record<string, unknown> = {}) {
  return {
    media: { width: 640, height: 480 },
    stageStyle: '',
    stage: { width: 640, height: 480 },
    zoom: 1,
    pan: { x: 0, y: 0 },
    well: undefined,
    strokes: [] as RepairStroke[],
    size: 12,
    onStroke: () => {},
    ...extra,
  };
}
const erase = (points: number[]): RepairStroke => ({ mode: 'erase', size: 20, points });
const paint = (points: number[]): RepairStroke => ({ mode: 'paint', size: 20, points });

describe('the found layer of MaskPaint', () => {
  it('is drawn only with a found mask', () => {
    const view = render(MaskPaint, props());
    expect(document.querySelector('.found-tint')).toBeNull();
    view.unmount();
    render(MaskPaint, props({ found: FOUND }));
    expect(document.querySelector('.found-tint')).not.toBeNull();
    // The paint's own tint is still there, as before.
    expect(document.querySelector('.mask-tint')).not.toBeNull();
  });

  it('uses the found picture as its mask, stretched over the whole photo', () => {
    render(MaskPaint, props({ found: FOUND }));
    const image = document.querySelector('mask.found-mask image')!;
    expect(image.getAttribute('href')).toBe(FOUND);
    expect(image.getAttribute('width')).toBe('640');
    expect(image.getAttribute('height')).toBe('480');
    expect(image.getAttribute('preserveAspectRatio')).toBe('none');
    expect(document.querySelector('.found-tint')?.getAttribute('mask')).toMatch(/^url\(#/);
  });

  it('an erase stroke is in the found layer’s mask, a paint stroke is not', () => {
    render(MaskPaint, props({ found: FOUND, strokes: [erase([10, 10, 30, 30]), paint([50, 50])] }));
    const paths = document.querySelectorAll('mask.found-mask path');
    expect(paths).toHaveLength(1);
    expect(paths[0].getAttribute('stroke')).toBe('black');
    expect(paths[0].getAttribute('d')).toBe('M10 10 L30 30');
    expect(paths[0].getAttribute('stroke-width')).toBe('20');
  });

  it('an erased found mark disappears at once: the stroke being drawn counts too', () => {
    render(MaskPaint, props({ found: FOUND, strokes: [] }));
    expect(document.querySelectorAll('mask.found-mask path')).toHaveLength(0);
  });

  it('M hides both layers', () => {
    render(MaskPaint, props({ found: FOUND, hidden: true }));
    const svg = document.querySelector('svg.mask-paint')!;
    expect(svg.classList.contains('hidden')).toBe(true);
    expect(svg.querySelector('.found-tint')).not.toBeNull();
    expect(svg.querySelector('.mask-tint')).not.toBeNull();
  });

  it('draws the outline only at the viewer’s zoom of 100 % and above', () => {
    render(MaskPaint, props({ found: FOUND }));
    expect(document.querySelector('.found-edge')).not.toBeNull();
    const radius = document.querySelector('feMorphology')?.getAttribute('radius');
    expect(Number(radius)).toBeCloseTo(1, 5);
    cleanup();
    render(MaskPaint, props({ found: FOUND, zoom: 0.5 }));
    expect(document.querySelector('.found-edge')).toBeNull();
    cleanup();
    // At 400 % one screen pixel is a quarter of a source pixel.
    render(MaskPaint, props({ found: FOUND, zoom: 4 }));
    expect(Number(document.querySelector('feMorphology')?.getAttribute('radius'))).toBeCloseTo(
      0.25,
      5,
    );
  });
});
