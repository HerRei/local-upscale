// @vitest-environment jsdom
import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  readBenchmarkAdded,
  readBenchmarkRunPrefs,
  writeBenchmarkAdded,
  writeBenchmarkRunPrefs,
} from './benchmarkPrefs';

describe('benchmarkPrefs', () => {
  beforeEach(() => {
    localStorage.clear();
    vi.restoreAllMocks();
  });

  it('defaults run preferences to modelSpeeds=true and kandinsky=false', () => {
    expect(readBenchmarkRunPrefs()).toEqual({ modelSpeeds: true, kandinsky: false });
  });

  it('persists and reads back model-speeds and kandinsky preferences under the existing keys', () => {
    writeBenchmarkRunPrefs({ modelSpeeds: false, kandinsky: true });
    expect(localStorage.getItem('localsr.benchmark.model-speeds')).toBe('false');
    expect(localStorage.getItem('localsr.benchmark.kandinsky')).toBe('true');
    expect(readBenchmarkRunPrefs()).toEqual({ modelSpeeds: false, kandinsky: true });

    writeBenchmarkRunPrefs({ modelSpeeds: true, kandinsky: false });
    expect(localStorage.getItem('localsr.benchmark.model-speeds')).toBe('true');
    expect(localStorage.getItem('localsr.benchmark.kandinsky')).toBe('false');
    expect(readBenchmarkRunPrefs()).toEqual({ modelSpeeds: true, kandinsky: false });
  });

  it('falls back to defaults when storage throws on run preferences', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });

    expect(readBenchmarkRunPrefs()).toEqual({ modelSpeeds: true, kandinsky: false });
    expect(() => writeBenchmarkRunPrefs({ modelSpeeds: false, kandinsky: true })).not.toThrow();
  });

  it('reads, deduplicates, and writes added benchmark model ids', () => {
    expect(readBenchmarkAdded()).toEqual([]);

    localStorage.setItem(
      'localsr.benchmark.added-models.v1',
      JSON.stringify(['model_a', 42, 'model_b', 'model_a', null]),
    );
    expect(readBenchmarkAdded()).toEqual(['model_a', 'model_b']);

    writeBenchmarkAdded(['model_x', 'model_y']);
    expect(localStorage.getItem('localsr.benchmark.added-models.v1')).toBe(
      JSON.stringify(['model_x', 'model_y']),
    );
    expect(readBenchmarkAdded()).toEqual(['model_x', 'model_y']);
  });

  it('handles corrupt JSON, non-array values, and storage errors for added models', () => {
    localStorage.setItem('localsr.benchmark.added-models.v1', '{not json');
    expect(readBenchmarkAdded()).toEqual([]);

    localStorage.setItem('localsr.benchmark.added-models.v1', JSON.stringify({ id: 'a' }));
    expect(readBenchmarkAdded()).toEqual([]);

    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('storage blocked');
    });

    expect(readBenchmarkAdded()).toEqual([]);
    expect(() => writeBenchmarkAdded(['model_a'])).not.toThrow();
  });
});
