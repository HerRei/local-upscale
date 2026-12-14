// @vitest-environment jsdom

import { afterEach, describe, expect, it, vi } from 'vitest';

const invoke = vi.hoisted(() => vi.fn());
vi.mock('@tauri-apps/api/core', () => ({ invoke }));

import { DEVDIAG_MARKER, createDevDiagBuffer, record, report, reset, snapshot } from './index';
import type { HostDevDiagReport } from './types';

afterEach(() => {
  reset();
  invoke.mockReset();
  delete (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__;
});

describe('window devdiag module', () => {
  it('bounds the ring buffer and preserves insertion order', () => {
    const buffer = createDevDiagBuffer(3);
    for (let i = 0; i < 5; i += 1) {
      buffer.record('preview', `req-${i}`, { seq: i, active: i % 2 === 0 });
    }
    const snap = buffer.snapshot();
    expect(snap.marker).toBe(DEVDIAG_MARKER);
    expect(snap.layer).toBe('window');
    expect(snap.capacity).toBe(3);
    expect(snap.recorded).toBe(5);
    expect(snap.dropped).toBe(2);
    expect(snap.events.map((event) => event.id)).toEqual(['req-2', 'req-3', 'req-4']);
    expect(snap.events.map((event) => event.fields.seq)).toEqual([2, 3, 4]);
  });

  it('sanitizes field scalars and clips long strings', () => {
    record('metric', 'm-1', {
      finite: 1.25,
      nan: Number.NaN,
      long: 'x'.repeat(300),
      flag: true,
    });
    const [event] = snapshot().events;
    expect(event.layer).toBe('window');
    expect(event.fields.finite).toBe(1.25);
    expect(event.fields.nan).toBe('NaN');
    expect(String(event.fields.long)).toHaveLength(256);
    expect(event.fields.flag).toBe(true);
  });

  it('merges window events with the host devdiag_report sorted by t_ms', async () => {
    vi.useFakeTimers();
    try {
      vi.setSystemTime(1000);
      record('ui', 'w-1', { step: 1 });
      vi.setSystemTime(3000);
      record('ui', 'w-2', { step: 2 });

      const hostReport: HostDevDiagReport = {
        marker: DEVDIAG_MARKER,
        layer: 'host',
        capacity: 16,
        recorded: 1,
        dropped: 0,
        events: [
          {
            t_ms: 2000,
            layer: 'host',
            kind: 'worker',
            id: 'h-1',
            fields: { ok: true },
          },
        ],
      };

      (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
      invoke.mockResolvedValueOnce(hostReport);

      const merged = await report();
      expect(invoke).toHaveBeenCalledWith('devdiag_report');
      expect(merged.marker).toBe(DEVDIAG_MARKER);
      expect(merged.host).toEqual(hostReport);
      expect(merged.events.map((event) => `${event.layer}:${event.id}`)).toEqual([
        'window:w-1',
        'host:h-1',
        'window:w-2',
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it('returns window-only events when host devdiag_report is unavailable', async () => {
    record('ui', 'solo');
    const merged = await report();
    expect(invoke).not.toHaveBeenCalled();
    expect(merged.host).toBeNull();
    expect(merged.events.map((event) => event.id)).toEqual(['solo']);

    (window as unknown as Record<string, unknown>).__TAURI_INTERNALS__ = {};
    invoke.mockRejectedValueOnce(new Error('unknown command'));
    const fallback = await report();
    expect(fallback.host).toBeNull();
    expect(fallback.events.map((event) => event.id)).toEqual(['solo']);
  });
});
