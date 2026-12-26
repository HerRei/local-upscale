// @vitest-environment jsdom
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createCompareWebglRenderer, isAppleWebKit } from './compareVideoWebgl';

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
    let videoDrawCalls = 0;
    vi.spyOn(HTMLCanvasElement.prototype, 'getContext').mockImplementation(function () {
      return {
        drawImage: vi.fn((src: unknown) => {
          drawCalls += 1;
          if (src === video) videoDrawCalls += 1;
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
    // One drawImage(video) into staging + two crops from the frozen staging frame.
    expect(videoDrawCalls).toBe(1);
    expect(drawCalls).toBe(3);
    expect(overlayCanvas.style.clipPath).toBe('inset(0 0 0 50%)');

    // Dragging the split divider 60 times while on the same frame must do 0 additional drawImage calls.
    for (let step = 1; step <= 60; step += 1) {
      const split = step / 61;
      expect(renderer!.draw(960, 1280, slot0, slot1, sourceFrame, split)).toBe(true);
    }
    expect(videoDrawCalls).toBe(1);
    expect(drawCalls).toBe(3);
    expect(overlayCanvas.style.clipPath).toContain('inset(0 0 0 ');

    // Next decoded video frame reads video once more and blits both slots from it.
    expect(renderer!.upload(video)).toBe('ok');
    expect(renderer!.draw(960, 1280, slot0, slot1, sourceFrame, 0.25)).toBe(true);
    expect(videoDrawCalls).toBe(2);
    expect(drawCalls).toBe(6);
    expect(overlayCanvas.style.clipPath).toBe('inset(0 0 0 25%)');

    renderer!.destroy();
    expect(stage.querySelectorAll('canvas')).toHaveLength(1);
  });
});

describe('isAppleWebKit', () => {
  const original = { ua: navigator.userAgent, platform: navigator.platform };
  const set = (ua: string, platform: string) => {
    Object.defineProperty(navigator, 'userAgent', { value: ua, configurable: true });
    Object.defineProperty(navigator, 'platform', { value: platform, configurable: true });
  };
  const macSafari =
    'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/26.6 Safari/605.1.15';

  afterEach(() => set(original.ua, original.platform));

  it('is true for WebKit on a Mac, an iPad and an iPhone', () => {
    set(macSafari, 'MacIntel');
    expect(isAppleWebKit()).toBe(true);
    set(macSafari, 'iPad');
    expect(isAppleWebKit()).toBe(true);
    set(
      macSafari.replace(
        'Macintosh; Intel Mac OS X 10_15_7',
        'iPhone; CPU iPhone OS 18_0 like Mac OS X',
      ),
      'iPhone',
    );
    expect(isAppleWebKit()).toBe(true);
  });

  it('is false for WebKit on Linux even with a Macintosh user agent (Playwright WebKit)', () => {
    set(macSafari, 'Linux x86_64');
    expect(isAppleWebKit()).toBe(false);
    set(
      'Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.0 Safari/605.1.15',
      'Linux x86_64',
    );
    expect(isAppleWebKit()).toBe(false);
  });

  it('falls back to the user agent when the platform is empty, and is false for Chromium', () => {
    set(macSafari, '');
    expect(isAppleWebKit()).toBe(true);
    set(
      'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36',
      'MacIntel',
    );
    expect(isAppleWebKit()).toBe(false);
  });
});
