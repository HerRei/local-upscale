import { describe, expect, it } from 'vitest';
import {
  contentIsManual,
  SHARED_MANUAL_CONTENT_KEY,
  contentFromAutopilot,
  guessContentFromMetadata,
  guessContentFromPixels,
  loadManualContent,
  MANUAL_CONTENT_STORAGE_KEY,
  saveManualContent,
} from './contentGuess';
import type { AutopilotPlan } from './types';

function makeFlatIllustrationRgba(w = 32, h = 32): Uint8ClampedArray {
  const buf = new Uint8ClampedArray(w * h * 4);
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      // Crisp cel-shaded blocks separated by dark ink lines
      const onLine = x === 10 || x === 21 || y === 12 || y === 22;
      if (onLine) {
        buf[i] = 15;
        buf[i + 1] = 15;
        buf[i + 2] = 20;
      } else if (y < 12) {
        buf[i] = 100;
        buf[i + 1] = 180;
        buf[i + 2] = 245;
      } else if (x < 10) {
        buf[i] = 240;
        buf[i + 1] = 200;
        buf[i + 2] = 175;
      } else {
        buf[i] = 230;
        buf[i + 1] = 75;
        buf[i + 2] = 90;
      }
      buf[i + 3] = 255;
    }
  }
  return buf;
}

function makeNaturalPhotoRgba(w = 32, h = 32): Uint8ClampedArray {
  const buf = new Uint8ClampedArray(w * h * 4);
  let seed = 1337;
  const rand = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    return (seed >> 16) / 32768;
  };
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      const gx = x / w;
      const gy = y / h;
      buf[i] = Math.min(255, Math.max(0, Math.round(60 + gx * 140 + (rand() - 0.5) * 28)));
      buf[i + 1] = Math.min(255, Math.max(0, Math.round(50 + gy * 150 + (rand() - 0.5) * 28)));
      buf[i + 2] = Math.min(
        255,
        Math.max(0, Math.round(45 + (1 - gx) * 130 + (rand() - 0.5) * 28)),
      );
      buf[i + 3] = 255;
    }
  }
  return buf;
}

function makeMonochromeGrainRgba(w = 32, h = 32): Uint8ClampedArray {
  const buf = new Uint8ClampedArray(w * h * 4);
  let seed = 42;
  const rand = () => {
    seed = (seed * 1103515245 + 12345) & 0x7fffffff;
    return (seed >> 16) / 32768;
  };
  for (let y = 0; y < h; y++) {
    for (let x = 0; x < w; x++) {
      const i = (y * w + x) * 4;
      // Midtone-heavy B&W scan with pronounced film grain
      const base = 128 + ((x + y) % 2 === 0 ? 14 : -14) + Math.round((rand() - 0.5) * 24);
      const v = Math.min(255, Math.max(0, base));
      buf[i] = v;
      buf[i + 1] = v;
      buf[i + 2] = v;
      buf[i + 3] = 255;
    }
  }
  return buf;
}

describe('guessContentFromMetadata', () => {
  it('detects interlaced and SD broadcast videos as old_video', () => {
    expect(
      guessContentFromMetadata({
        name: 'clip01.mov',
        path: '/Users/me/clip01.mov',
        kind: 'video',
        width: 720,
        height: 576,
        fps: 25,
        field_order: 'tff',
      }).content,
    ).toBe('old_video');

    expect(
      guessContentFromMetadata({
        name: 'family_1998.mp4',
        path: '/Users/me/family_1998.mp4',
        kind: 'video',
        width: 640,
        height: 480,
        fps: 29.97,
        field_order: 'progressive',
      }).content,
    ).toBe('old_video');

    expect(
      guessContentFromMetadata({
        name: 'wedding_vhs_capture.mp4',
        path: '/Users/me/wedding_vhs_capture.mp4',
        kind: 'video',
        width: 1920,
        height: 1080,
        fps: 30,
      }).content,
    ).toBe('old_video');
  });

  it('detects film scans and classic 16/18 fps silent reels as film', () => {
    expect(
      guessContentFromMetadata({
        name: 'kodak_portra_400_frame12.tif',
        path: '/scans/kodak_portra_400_frame12.tif',
        kind: 'image',
        width: 2400,
        height: 1600,
        fps: 0,
      }).content,
    ).toBe('film');

    expect(
      guessContentFromMetadata({
        name: 'reel03.mov',
        path: '/Users/me/reel03.mov',
        kind: 'video',
        width: 1440,
        height: 1080,
        fps: 18,
      }).content,
    ).toBe('film');
  });

  it('detects artwork and anime names as illustration and leaves normal camera files as photo', () => {
    expect(
      guessContentFromMetadata({
        name: 'hero_anime_panel.png',
        path: '/art/hero_anime_panel.png',
        kind: 'image',
        width: 1024,
        height: 1024,
        fps: 0,
      }).content,
    ).toBe('illustration');

    expect(
      guessContentFromMetadata({
        name: 'IMG_4821.jpg',
        path: '/Users/me/Photos/IMG_4821.jpg',
        kind: 'image',
        width: 4032,
        height: 3024,
        fps: 0,
      }),
    ).toMatchObject({ content: 'photo', confidence: 'default' });
  });

  it('a FITS file reads as Astro when an astro model is available', () => {
    const fits = {
      name: 'M31.fits',
      path: '/astro/M31.fits',
      kind: 'image' as const,
      width: 4144,
      height: 2822,
      fps: 0,
      source_format: 'fits',
    };
    const astroAvailable = [{ content: ['astro' as const], availability: 'available' as const }];
    const astroStandInOnly = [
      { content: ['astro' as const], availability: 'coming_soon' as const },
    ];
    expect(guessContentFromMetadata(fits, { models: astroAvailable }).content).toBe('astro');
    expect(guessContentFromMetadata(fits, { models: astroStandInOnly }).content).toBe('photo');
    expect(guessContentFromMetadata(fits).content).toBe('photo');
  });
});

describe('guessContentFromPixels', () => {
  it('classifies flat cel-shaded artwork with ink lines as illustration', () => {
    const guess = guessContentFromPixels(makeFlatIllustrationRgba(), 32, 32, 'image');
    expect(guess?.content).toBe('illustration');
  });

  it('does not misclassify a normal gradient/textured color photo', () => {
    const guess = guessContentFromPixels(makeNaturalPhotoRgba(), 32, 32, 'image');
    expect(guess).toBeNull();
  });

  it('classifies monochrome midtone-grained scans as film', () => {
    const guess = guessContentFromPixels(makeMonochromeGrainRgba(), 32, 32, 'image');
    expect(guess?.content).toBe('film');
  });
});

describe('contentFromAutopilot', () => {
  it('extracts confirmed content from Autopilot findings or change for the matching media', () => {
    const plan = {
      media_id: 'm1',
      findings: [
        {
          defect: 'content',
          level: 'clear',
          severity: 0.9,
          sure: true,
          evidence: { kind: 'film' },
        },
      ],
    } as unknown as AutopilotPlan;
    expect(contentFromAutopilot(plan, 'm1')).toBe('film');
    expect(contentFromAutopilot(plan, 'm2')).toBeNull();
  });
});

describe('manual content persistence', () => {
  it('saves and reloads valid per-media manual content picks across restarts', () => {
    const store = new Map<string, string>();
    const prevWindow = globalThis.window;
    Object.defineProperty(globalThis, 'window', {
      configurable: true,
      value: {
        localStorage: {
          getItem: (key: string) => store.get(key) ?? null,
          setItem: (key: string, value: string) => store.set(key, value),
          removeItem: (key: string) => store.delete(key),
        },
      },
    });
    try {
      saveManualContent(
        new Map([
          ['clip-1', 'photo'],
          ['clip-2', 'film'],
        ]),
      );
      expect(store.has(MANUAL_CONTENT_STORAGE_KEY)).toBe(true);
      const loaded = loadManualContent();
      expect(loaded.get('clip-1')).toBe('photo');
      expect(loaded.get('clip-2')).toBe('film');
    } finally {
      Object.defineProperty(globalThis, 'window', { configurable: true, value: prevWindow });
    }
  });
});

describe('contentIsManual', () => {
  it('counts a pick for all files for every file that shares the settings (B2-01)', () => {
    const manual = new Map([[SHARED_MANUAL_CONTENT_KEY, 'photo' as const]]);
    expect(contentIsManual(manual, { id: 'a', own_settings: null })).toBe(true);
    expect(contentIsManual(manual, { id: 'b' })).toBe(true);
    expect(contentIsManual(manual, { id: 'c', own_settings: { content: 'film' } as never })).toBe(
      false,
    );
    expect(
      contentIsManual(new Map([['c', 'film' as const]]), { id: 'c', own_settings: null }),
    ).toBe(true);
    expect(contentIsManual(new Map(), { id: 'a' })).toBe(false);
    expect(contentIsManual(manual, undefined)).toBe(false);
  });
});
