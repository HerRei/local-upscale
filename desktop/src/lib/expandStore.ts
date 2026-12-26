/**
 * Generative Expand (Labs): the Edit task's Expand mode, its own prompt and what is set per
 * photo. Window state, like a painted mask until the job starts (a new window starts on Change);
 * nothing here runs unless Settings › Labs › Expand is on and the engine lists `edit_expand`.
 */
import { writable } from 'svelte/store';
import { isEmpty, NO_SIDES, type Shape, type Sides } from './expand';

/**
 * The sides to add, by media id. A photo without an entry has no expansion. Kept while Mode is
 * Change too, but only Mode = Expand sends them.
 */
export const expandSides = writable<Record<string, Sides>>({});
export const expandShape = writable<Record<string, Shape>>({});
/** Edit › Mode: false = Change, true = Expand. */
export const expandMode = writable(false);
/** What the new area should show: Expand's own, optional prompt (never the Change prompt). */
export const expandPrompt = writable('');

export const FEATURE = 'edit_expand';

export function expandAvailable(features: readonly string[] | undefined, labsOn: boolean): boolean {
  return Boolean(labsOn && features?.includes(FEATURE));
}

export function setExpand(mediaId: string, sides: Sides): void {
  expandSides.update((all) => {
    const next = { ...all };
    if (isEmpty(sides)) delete next[mediaId];
    else next[mediaId] = sides;
    return next;
  });
}

export function setExpandShape(mediaId: string, shape: Shape): void {
  expandShape.update((all) => {
    const next = { ...all };
    if (shape === 'free') delete next[mediaId];
    else next[mediaId] = shape;
    return next;
  });
}

export function clearExpand(mediaId: string): void {
  setExpand(mediaId, NO_SIDES);
  setExpandShape(mediaId, 'free');
}

/**
 * The new size of the Expand job that runs, or null: the status bar's second line names it
 * ("Expand to 5333 × 3000 · step 2 of 4"). Set by the app while such a job is the active one.
 */
export const expandRun = writable<{ width: number; height: number } | null>(null);

export function setExpandRun(run: { width: number; height: number } | null): void {
  expandRun.set(run);
}
