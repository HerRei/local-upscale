import { timeAmount } from './format';

export interface SyncDecision {
  seekTo: number | null;
  playbackRate: number;
}

export function commonDuration(first: number, second: number): number {
  const values = [first, second].filter((value) => Number.isFinite(value) && value > 0);
  return values.length ? Math.min(...values) : 0;
}

export function synchronizationDecision(
  primaryTime: number,
  secondaryTime: number,
  paused: boolean,
  basePlaybackRate: number,
  fps = 0,
): SyncDecision {
  const base = Math.max(0.25, Math.min(4, basePlaybackRate));
  const drift = primaryTime - secondaryTime;
  const seekThreshold = fps > 0 ? Math.min(0.09, 1.5 / fps) : 0.09;
  if (!Number.isFinite(drift) || Math.abs(drift) > seekThreshold) {
    return {
      seekTo: Number.isFinite(primaryTime) ? Math.max(0, primaryTime) : 0,
      playbackRate: base,
    };
  }
  if (paused || Math.abs(drift) < (fps > 0 ? Math.min(0.025, 0.25 / fps) : 0.025))
    return { seekTo: null, playbackRate: base };
  // A small one-way rate correction avoids visible seek oscillation. Once
  // drift falls inside the dead band the exact user-selected rate is restored.
  return {
    seekTo: null,
    playbackRate: Math.max(0.25, Math.min(4, base + (drift > 0 ? 0.03 : -0.03))),
  };
}

export function formatMediaTime(seconds: number, fractional = false): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '0:00';
  if (fractional) return timeAmount(seconds.toFixed(2), 's');
  const rounded = Math.floor(seconds);
  return `${Math.floor(rounded / 60)}:${String(rounded % 60).padStart(2, '0')}`;
}
