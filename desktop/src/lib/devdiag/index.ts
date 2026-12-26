import { invoke } from '@tauri-apps/api/core';
import type {
  DevDiagEvent,
  DevDiagReport,
  DevDiagScalar,
  DevDiagSnapshot,
  HostDevDiagReport,
} from './types';

export const DEVDIAG_MARKER = '__LOCALSR_DEVDIAG__';
export const DEFAULT_CAPACITY = 2048;
const MAX_FIELD_STRING_LENGTH = 256;

function sanitizeFields(fields: Record<string, DevDiagScalar>): Record<string, DevDiagScalar> {
  const clean: Record<string, DevDiagScalar> = {};
  for (const [key, value] of Object.entries(fields)) {
    if (typeof value === 'boolean') {
      clean[key] = value;
    } else if (typeof value === 'number') {
      clean[key] = Number.isFinite(value) ? value : String(value);
    } else if (typeof value === 'string') {
      clean[key] =
        value.length <= MAX_FIELD_STRING_LENGTH ? value : value.slice(0, MAX_FIELD_STRING_LENGTH);
    }
  }
  return clean;
}

export interface DevDiagBuffer {
  record: (kind: string, id: string, fields?: Record<string, DevDiagScalar>) => void;
  snapshot: () => DevDiagSnapshot;
  reset: () => void;
}

export function createDevDiagBuffer(capacity = DEFAULT_CAPACITY): DevDiagBuffer {
  const limit = Math.max(1, Math.floor(capacity));
  let events: DevDiagEvent[] = [];
  let recorded = 0;
  let dropped = 0;

  return {
    record(kind: string, id: string, fields: Record<string, DevDiagScalar> = {}): void {
      const event: DevDiagEvent = {
        t_ms: Date.now(),
        layer: 'window',
        kind,
        id,
        fields: sanitizeFields(fields),
      };
      if (events.length >= limit) {
        events.shift();
        dropped += 1;
      }
      recorded += 1;
      events.push(event);
    },
    snapshot(): DevDiagSnapshot {
      return {
        marker: DEVDIAG_MARKER,
        layer: 'window',
        capacity: limit,
        recorded,
        dropped,
        events: events.map((event) => ({ ...event, fields: { ...event.fields } })),
      };
    },
    reset(): void {
      events = [];
      recorded = 0;
      dropped = 0;
    },
  };
}

const defaultBuffer = createDevDiagBuffer(DEFAULT_CAPACITY);

export function record(kind: string, id: string, fields: Record<string, DevDiagScalar> = {}): void {
  defaultBuffer.record(kind, id, fields);
}

export function snapshot(): DevDiagSnapshot {
  return defaultBuffer.snapshot();
}

export function reset(): void {
  defaultBuffer.reset();
}

async function fetchDefaultHostReport(): Promise<HostDevDiagReport | null> {
  if (typeof window === 'undefined' || !('__TAURI_INTERNALS__' in window)) {
    return null;
  }
  try {
    const result = await invoke<HostDevDiagReport | null>('devdiag_report');
    return result && Array.isArray(result.events) ? result : null;
  } catch {
    return null;
  }
}

export async function report(
  fetchHost: () => Promise<HostDevDiagReport | null> = fetchDefaultHostReport,
): Promise<DevDiagReport> {
  const windowSnapshot = snapshot();
  const hostReport = await fetchHost();
  const merged = [...windowSnapshot.events, ...(hostReport?.events ?? [])]
    .map((event, index) => ({ event, index }))
    .sort((a, b) => a.event.t_ms - b.event.t_ms || a.index - b.index)
    .map(({ event }) => event);

  return {
    marker: DEVDIAG_MARKER,
    window: windowSnapshot,
    host: hostReport,
    events: merged,
  };
}
