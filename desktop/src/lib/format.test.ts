import { describe, expect, it } from 'vitest';
import {
  formatBytes,
  formatClipLength,
  formatDuration,
  formatRoughDuration,
  keepUnits,
  spokenRoughDuration,
} from './format';

describe('format', () => {
  it('gives a clip under a second its hundredths, not 0 s (GUI test R2 B2-10)', () => {
    expect(formatClipLength(0.04)).toBe('0.04 s');
    expect(formatClipLength(0.5)).toBe('0.5 s');
    expect(formatClipLength(10)).toBe(formatDuration(10));
    expect(formatClipLength(125)).toBe('2:05');
  });

  it('formats bounded human-readable values', () => {
    expect(formatBytes(1000 ** 3)).toBe('1.0 GB');
    expect(formatBytes(1024 ** 3)).toBe('1.1 GB');
    expect(formatDuration(125)).toBe('2:05');
  });
  it('writes a size below one byte in bytes, never with a missing unit', () => {
    expect(formatBytes(0.5)).toBe('1 B');
    expect(formatBytes(1e-9)).not.toMatch(/undefined|NaN/);
  });
});

describe('formatRoughDuration', () => {
  it('rounds as a rating does, not as a countdown', () => {
    expect([0.4, 4.4, 23, 58, 200, 4980].map((seconds) => formatRoughDuration(seconds))).toEqual([
      'under 1 s',
      '≈ 4 s',
      '≈ 25 s',
      '≈ 1 min',
      '≈ 3 min',
      '≈ 1 h 20 min',
    ]);
  });

  it('keeps the steps at their edges', () => {
    expect(formatRoughDuration(1)).toBe('≈ 1 s');
    expect(formatRoughDuration(9.4)).toBe('≈ 9 s');
    expect(formatRoughDuration(9.6)).toBe('≈ 10 s');
    expect(formatRoughDuration(57.4)).toBe('≈ 55 s');
    expect(formatRoughDuration(57.5)).toBe('≈ 1 min');
    expect(formatRoughDuration(3560)).toBe('≈ 59 min');
    expect(formatRoughDuration(3570)).toBe('≈ 1 h');
    expect(formatRoughDuration(7200)).toBe('≈ 2 h');
    expect(formatRoughDuration(0)).toBe('');
    expect(formatRoughDuration(Number.NaN)).toBe('');
  });

  it('gives a frame one decimal under ten seconds', () => {
    expect(formatRoughDuration(1.44, true)).toBe('≈ 1.4 s');
    expect(formatRoughDuration(0.04, true)).toBe('≈ 0.1 s');
    expect(formatRoughDuration(9.94, true)).toBe('≈ 9.9 s');
    expect(formatRoughDuration(12, true)).toBe('≈ 10 s');
  });

  it('speaks the same figures', () => {
    expect(
      [0.4, 1, 12, 58, 200, 4980, 7200].map((seconds) => spokenRoughDuration(seconds)),
    ).toEqual([
      'under 1 second',
      'about 1 second',
      'about 10 seconds',
      'about 1 minute',
      'about 3 minutes',
      'about 1 hour 20 minutes',
      'about 2 hours',
    ]);
    expect(spokenRoughDuration(1.4, true)).toBe('about 1.4 seconds');
  });
});

describe('W-22 #10: timeline end duration', () => {
  it('11.6 s reads 0:12 on the timeline', async () => {
    const mod = (await import('./format')) as Record<string, unknown>;
    const formatTimelineEnd = mod.formatTimelineEnd as (
      seconds: number,
      fractional?: boolean,
    ) => string;
    expect(typeof formatTimelineEnd).toBe('function');
    expect(formatTimelineEnd(11.6)).toBe('0:12');
    expect(formatTimelineEnd(11.4)).toBe('0:11');
    expect(formatTimelineEnd(59.6)).toBe('1:00');
    expect(formatTimelineEnd(0.45, true)).toBe('0.45 s');
  });
});

describe('keepSizeTogether (GUI campaign A-16)', () => {
  it('joins a size and its unit with no-break spaces and leaves the rest alone', async () => {
    const { keepSizeTogether } = await import('./format');
    expect(keepSizeTogether('Upscale ×4 to 6400 × 4268 px')).toBe(
      'Upscale ×4 to 6400\u00a0×\u00a04268\u00a0px',
    );
    expect(keepSizeTogether('1920 × 1080')).toBe('1920\u00a0×\u00a01080');
    expect(keepSizeTogether('Upscale 4×')).toBe('Upscale 4×');
  });
});

describe('keepUnits (GUI campaign B02, D-04)', () => {
  it('ties a size to its unit and leaves other spaces alone', () => {
    expect(keepUnits('Labs · 7.3 GB download')).toBe('Labs · 7.3\u00a0GB download');
    expect(keepUnits('12,3 GB herunterladen · 8 MB')).toBe(
      '12,3\u00a0GB herunterladen · 8\u00a0MB',
    );
    expect(keepUnits('4 steps · 2 Boxes')).toBe('4 steps · 2 Boxes');
    expect(keepUnits('Apple Neural Engine · 16 GB Unified · macOS (arm64)')).toBe(
      'Apple Neural Engine · 16\u00a0GB Unified · macOS (arm64)',
    );
  });
});
