// @vitest-environment jsdom
import { cleanup, render } from '@testing-library/svelte';
import { afterEach, describe, expect, it, vi } from 'vitest';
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
const exclude = (points: number[]): RepairStroke => ({ mode: 'exclude', size: 20, points });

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

  it('draws a two-tone halo of one screen pixel each whenever the found layer shows', () => {
    render(MaskPaint, props({ found: FOUND }));
    expect(document.querySelector('.found-halo-dark')).not.toBeNull();
    expect(document.querySelector('.found-halo-light')).not.toBeNull();
    const radii = Array.from(document.querySelectorAll('feMorphology')).map((node) =>
      Number(node.getAttribute('radius')),
    );
    // The dark line is one pixel outside the shape, the light one two pixels out.
    expect(radii).toEqual([1, 1, 2]);
    cleanup();
    // At any zoom: a screen pixel is a quarter of a source pixel at 400 %, two at half the size.
    render(MaskPaint, props({ found: FOUND, zoom: 4 }));
    expect(
      Array.from(document.querySelectorAll('feMorphology')).map((node) =>
        Number(node.getAttribute('radius')),
      ),
    ).toEqual([0.25, 0.25, 0.5]);
    cleanup();
    render(MaskPaint, props({ found: FOUND, zoom: 0.5 }));
    expect(document.querySelector('.found-halo-dark')).not.toBeNull();
  });

  it('the paint is a flat fill without a halo, and there is no halo without found marks', () => {
    render(MaskPaint, props({ strokes: [paint([10, 10, 30, 30])] }));
    expect(document.querySelector('.found-halo-dark')).toBeNull();
    expect(document.querySelector('.found-halo-light')).toBeNull();
    expect(document.querySelector('feMorphology')).toBeNull();
    expect(document.querySelector('.mask-tint')?.getAttribute('filter')).toBeNull();
    expect(document.querySelector('.mask-tint')?.closest('g[filter]')).toBeNull();
  });

  it('draws exclude strokes in a hatched layer, with erase black in both masks and M hiding both', () => {
    render(
      MaskPaint,
      props({
        strokes: [paint([10, 10, 30, 10]), exclude([10, 40, 30, 40]), erase([20, 10, 20, 40])],
      }),
    );
    expect(document.querySelector('.exclude-tint')).not.toBeNull();
    expect(document.querySelector('pattern .exclude-hatch')).not.toBeNull();
    const maskIds = Array.from(document.querySelectorAll('defs > mask')).map((m) => m.id);
    expect(maskIds).toHaveLength(2);
    const paintMaskPaths = Array.from(
      document.getElementById(maskIds[0])?.querySelectorAll('path') ?? [],
    );
    const excludeMaskPaths = Array.from(
      document.getElementById(maskIds[1])?.querySelectorAll('path') ?? [],
    );
    expect(paintMaskPaths.map((p) => p.getAttribute('stroke'))).toEqual([
      'white',
      'black',
      'black',
    ]);
    expect(excludeMaskPaths.map((p) => p.getAttribute('stroke'))).toEqual([
      'black',
      'white',
      'black',
    ]);
    cleanup();
    render(
      MaskPaint,
      props({
        strokes: [paint([10, 10]), exclude([20, 20])],
        hidden: true,
      }),
    );
    const svg = document.querySelector('svg.mask-paint')!;
    expect(svg.classList.contains('hidden')).toBe(true);
    expect(svg.querySelector('.exclude-tint')).not.toBeNull();
    expect(svg.querySelector('.mask-tint')).not.toBeNull();
  });

  it('Not text writes exclude and Alt swaps Text <-> Not text while leaving Erase alone', () => {
    const onStroke = (stroke: RepairStroke) => recorded.push(stroke);
    const recorded: RepairStroke[] = [];
    const { component } = render(
      MaskPaint,
      props({ mode: 'exclude', allowExclude: true, onStroke }),
    );
    const ev = (altKey: boolean) => ({ clientX: 10, clientY: 10, altKey }) as PointerEvent;
    component.begin(ev(false));
    component.end();
    component.begin(ev(true));
    component.end();
    expect(recorded.map((s) => s.mode)).toEqual(['exclude', 'paint']);
    cleanup();
    recorded.length = 0;
    const eraseView = render(MaskPaint, props({ mode: 'erase', allowExclude: true, onStroke }));
    eraseView.component.begin(ev(true));
    eraseView.component.end();
    expect(recorded.map((s) => s.mode)).toEqual(['erase']);
  });

  it('draws closed outlines for text lines with non-scaling-stroke and M hides them', () => {
    const view = render(MaskPaint, props());
    expect(document.querySelector('.text-outlines')).toBeNull();
    view.unmount();

    const first = [10, 20, 110, 20, 110, 40, 10, 40];
    const second = [15, 60, 95, 60, 95, 80, 15, 80];
    render(MaskPaint, props({ textLines: [first, second] }));
    const paths = Array.from(document.querySelectorAll('.text-outlines .text-line-outline'));
    expect(paths).toHaveLength(2);
    expect(paths[0].getAttribute('d')).toBe('M10 20 L110 20 110 40 10 40 Z');
    expect(paths[0].getAttribute('vector-effect')).toBe('non-scaling-stroke');
    cleanup();

    render(MaskPaint, props({ textLines: [first], hidden: true }));
    const svg = document.querySelector('svg.mask-paint')!;
    expect(svg.classList.contains('hidden')).toBe(true);
    expect(svg.querySelector('.text-outlines .text-line-outline')).not.toBeNull();
  });

  it('readonly adds no strokes and renders no brush ring', () => {
    const onStroke = vi.fn();
    const { component } = render(
      MaskPaint,
      props({
        readonly: true,
        strokes: [paint([10, 10, 40, 40])],
        ring: { x: 100, y: 100 },
        onStroke,
      }),
    );
    expect(document.querySelector('.brush-ring')).toBeNull();
    const ev = { clientX: 20, clientY: 20, altKey: false } as PointerEvent;
    component.begin(ev);
    component.extend(ev);
    component.end();
    expect(onStroke).not.toHaveBeenCalled();
  });
});
