/**
 * Session-wide once-per-launch gate for the hold-M comparison hint.
 * Shared across the main preview, the video comparison and the preview square.
 */
let shownHoldMHintOnce = false;

/** Claim the one-time hint for this app session; returns false once already shown. */
export function claimHoldMHint(): boolean {
  if (shownHoldMHintOnce) return false;
  shownHoldMHintOnce = true;
  return true;
}

/** Reset the session flag for unit tests. */
export function resetHoldMHint(): void {
  shownHoldMHintOnce = false;
}
