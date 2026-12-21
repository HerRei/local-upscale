import type { EnhanceSettings, MediaItem } from './types';

export interface MediaSettingsWriterOptions {
  write: (mediaId: string, settings: EnhanceSettings | null) => Promise<void>;
  onError?: (error: unknown, mediaId: string) => void;
}

export type MediaSettingsSettleResult =
  { ok: true } | { ok: false; mediaId: string; error: unknown };

export interface MediaSettingsWriter {
  /** Queue a per-item Enhance settings write (or `null` reset), serialized per media ID. */
  enqueue: (mediaId: string, settings: EnhanceSettings | null) => void;
  /** Capture a refresh token before requesting a host snapshot. */
  beginRefresh: () => number;
  /** Keep the latest local overlay for any item whose latest write was not acknowledged before `refreshToken`. */
  applyRefresh: (media: MediaItem[], refreshToken: number) => MediaItem[];
  /** Await (and retry if previously failed) the latest write for each applicable media ID. */
  settle: (mediaIds: readonly string[]) => Promise<MediaSettingsSettleResult>;
  /** Drop tracked write state for a removed item. */
  forget: (mediaId: string) => void;
  /** Drop all tracked write state (e.g. after clearing the list). */
  clear: () => void;
  /** Stop draining queued writes and reporting errors after unmount. */
  dispose: () => void;
}

type WriteStepResult = { ok: true; seq: number } | { ok: false; seq: number; error: unknown };

interface MediaWriteEntry {
  latestValue: EnhanceSettings | null;
  latestSeq: number;
  ackedSeq: number;
  ackedRefreshSeq: number;
  failedSeq: number;
  failedError?: unknown;
  inFlight?: Promise<WriteStepResult>;
  inFlightSeq?: number;
}

function cloneSettings(value: EnhanceSettings | null): EnhanceSettings | null {
  return value === null ? null : structuredClone(value);
}

/**
 * Serializes per-photo `set_media_settings` writes independently per media ID so rapid updates
 * and resets to shared (`null`) cannot reach SQLite out of order, preserves the latest local
 * overlay across stale host refreshes until acknowledged, and lets Start await the latest
 * applicable writes without globally serializing unrelated photos.
 */
export function createMediaSettingsWriter(
  options: MediaSettingsWriterOptions,
): MediaSettingsWriter {
  const entries = new Map<string, MediaWriteEntry>();
  let refreshSeq = 0;
  let disposed = false;

  function sendLatest(mediaId: string, entry: MediaWriteEntry): Promise<WriteStepResult> {
    const targetSeq = entry.latestSeq;
    const targetValue = cloneSettings(entry.latestValue);
    entry.inFlightSeq = targetSeq;
    let step: Promise<WriteStepResult> | undefined;
    step = (async (): Promise<WriteStepResult> => {
      try {
        await options.write(mediaId, targetValue);
        if (!disposed && entries.get(mediaId) === entry) {
          entry.ackedSeq = Math.max(entry.ackedSeq, targetSeq);
          if (entry.ackedSeq >= entry.latestSeq) {
            entry.ackedRefreshSeq = refreshSeq;
            entry.failedSeq = 0;
            entry.failedError = undefined;
          }
        }
        return { ok: true, seq: targetSeq };
      } catch (error) {
        if (!disposed && entries.get(mediaId) === entry && entry.latestSeq === targetSeq) {
          entry.failedSeq = targetSeq;
          entry.failedError = error;
          options.onError?.(error, mediaId);
        }
        return { ok: false, seq: targetSeq, error };
      } finally {
        if (entry.inFlight === step) {
          entry.inFlight = undefined;
          entry.inFlightSeq = undefined;
        }
      }
    })();
    entry.inFlight = step;
    return step;
  }

  async function drain(mediaId: string, entry: MediaWriteEntry): Promise<void> {
    while (!disposed && entries.get(mediaId) === entry && entry.ackedSeq < entry.latestSeq) {
      const step = entry.inFlight ?? sendLatest(mediaId, entry);
      const outcome = await step;
      if (disposed || entries.get(mediaId) !== entry) return;
      if (!outcome.ok && entry.latestSeq <= outcome.seq) {
        return;
      }
    }
  }

  async function settleOne(mediaId: string): Promise<MediaSettingsSettleResult> {
    while (!disposed) {
      const entry = entries.get(mediaId);
      if (!entry) return { ok: true };
      if (entry.inFlight) {
        const waitedSeq = entry.inFlightSeq ?? entry.latestSeq;
        const outcome = await entry.inFlight;
        if (disposed || entries.get(mediaId) !== entry) return { ok: true };
        if (!outcome.ok) {
          if (entry.latestSeq > waitedSeq) continue;
          entry.failedSeq = 0;
          return { ok: false, mediaId, error: outcome.error };
        }
        continue;
      }
      if (entry.ackedSeq >= entry.latestSeq) {
        return { ok: true };
      }
      if (entry.failedSeq === entry.latestSeq) {
        // Report an unacknowledged failure to this admission attempt before allowing a retry.
        const error = entry.failedError;
        entry.failedSeq = 0;
        return { ok: false, mediaId, error };
      }
      const outcome = await sendLatest(mediaId, entry);
      if (disposed || entries.get(mediaId) !== entry) return { ok: true };
      if (!outcome.ok) {
        if (entry.latestSeq > outcome.seq) continue;
        entry.failedSeq = 0;
        return { ok: false, mediaId, error: outcome.error };
      }
    }
    return { ok: true };
  }

  return {
    enqueue(mediaId, settings) {
      if (disposed) return;
      let entry = entries.get(mediaId);
      if (!entry) {
        entry = {
          latestValue: cloneSettings(settings),
          latestSeq: 1,
          ackedSeq: 0,
          ackedRefreshSeq: Number.POSITIVE_INFINITY,
          failedSeq: 0,
        };
        entries.set(mediaId, entry);
      } else {
        entry.latestValue = cloneSettings(settings);
        entry.latestSeq += 1;
        entry.ackedRefreshSeq = Number.POSITIVE_INFINITY;
        entry.failedSeq = 0;
        entry.failedError = undefined;
      }
      if (!entry.inFlight) {
        void drain(mediaId, entry);
      }
    },

    beginRefresh() {
      refreshSeq += 1;
      return refreshSeq;
    },

    applyRefresh(media, refreshToken) {
      if (!entries.size || !media.length) return media;
      let changed = false;
      const next = media.map((item) => {
        const entry = entries.get(item.id);
        if (!entry) return item;
        const keepLocal = entry.ackedSeq < entry.latestSeq || refreshToken <= entry.ackedRefreshSeq;
        if (!keepLocal) return item;
        changed = true;
        return { ...item, own_settings: cloneSettings(entry.latestValue) };
      });
      return changed ? next : media;
    },

    async settle(mediaIds) {
      const unique = [...new Set(mediaIds)];
      if (!unique.length || disposed) return { ok: true };
      const results = await Promise.all(unique.map((id) => settleOne(id)));
      return results.find((result) => !result.ok) ?? { ok: true };
    },

    forget(mediaId) {
      entries.delete(mediaId);
    },

    clear() {
      entries.clear();
    },

    dispose() {
      disposed = true;
      entries.clear();
    },
  };
}
