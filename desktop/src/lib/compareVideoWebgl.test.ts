// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createCompareWebglRenderer } from './compareVideoWebgl';

describe('createCompareWebglRenderer (Apple WebKit IOSurface path)', () => {
  const originalUa = navigator.userAgent;

  afterEach(() => {
    Object.defineProperty(navigator, 'userAgent', {
      value: originalUa,
      configurable: true,
    });
    vi.restoreAllMocks();
  });

  it('draws each slot once per uploaded video frame and updates divider split via clip-path with zero extra drawImage calls', () => {
    Object.defineProperty(navigator, 'userAgent', {
      value:
        'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)',
      configurable: true,
    });

    const stage = document.createElement('div');
    const baseCanvas = document.createElement('canvas');
    stage.appendChild(baseCanvas);

    let drawCalls = 0;
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function () {
      return {
        drawImage: vi.fn(() => {
          drawCalls += 1;
        }),
      } as unknown as CanvasRenderingContext2D;
    });

    const renderer = createCompareWebglRenderer(baseCanvas);
    expect(renderer).not.toBeNull();
    expect(stage.querySelectorAll('canvas')).toHaveLength(2);
    const overlayCanvas = stage.querySelectorAll('canvas')[1];

    const video = document.createElement('video');
    Object.defineProperties(video, {
      readyState: { value: 4, configurable: true },
      videoWidth: { value: 1924, configurable: true },
      videoHeight: { value: 1280, configurable: true },
    });

    const slot0 = { x: 0, y: 0, width: 960, height: 1280 };
    const slot1 = { x: 964, y: 0, width: 960, height: 1280 };
    const sourceFrame = { width: 1924, height: 1280 };

    expect(renderer!.upload(video)).toBe('ok');
    expect(renderer!.draw(960, 1280, slot0, slot1, sourceFrame, 0.5)).toBe(true);
    expect(drawCalls).toBe(2);
    expect(overlayCanvas.style.clipPath).toBe('inset(0 0 0 50%)');

    // Dragging the split divider 60 times while on the same frame must do 0 additional drawImage calls.
    for (let step = 1; step <= 60; step += 1) {
      const split = step / 61;
      expect(renderer!.draw(960, 1280, slot0, slot1, sourceFrame, split)).toBe(true);
    }
    expect(drawCalls).toBe(2);
    expect(overlayCanvas.style.clipPath).toContain('inset(0 0 0 ');

    // Next decoded video frame uploads and blits both slots once more.
    expect(renderer!.upload(video)).toBe('ok');
    expect(renderer!.draw(960, 1280, slot0, slot1, sourceFrame, 0.25)).toBe(true);
    expect(drawCalls).toBe(4);
    expect(overlayCanvas.style.clipPath).toBe('inset(0 0 0 25%)');

    renderer!.destroy();
    expect(stage.querySelectorAll('canvas')).toHaveLength(1);
  });
});
