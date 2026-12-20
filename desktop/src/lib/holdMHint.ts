/**
 * Session-wide once-per-launch gates for comparison shortcut hints.
 * The main preview and video comparison share the hold-M claim; the preview
 * square has its own claim so the main viewer cannot consume it first.
 */
let shownHoldMHintOnce = false;
let shownPatchKeysHintOnce = false;

/** Claim the one-time hold-M hint for this app session; returns false once already shown. */
export function claimHoldMHint(): boolean {
  if (shownHoldMHintOnce) return false;
  shownHoldMHintOnce = true;
  return true;
}

/** Claim the one-time Space+M hint on the preview square for this app session. */
export function claimPatchKeysHint(): boolean {
  if (shownPatchKeysHintOnce) return false;
  shownPatchKeysHintOnce = true;
  return true;
}

/** Reset the main viewer hold-M session flag for unit tests. */
export function resetHoldMHint(): void {
  shownHoldMHintOnce = false;
}

/** Reset the preview square keys-hint session flag for unit tests. */
export function resetPatchKeysHint(): void {
  shownPatchKeysHintOnce = false;
}
