/**
 * Generative Expand (Labs): what is set per photo and which photo is being expanded. Kept in the
 * window, like a painted mask is until the job starts; nothing here runs unless Settings › Labs
 * › Expand is on and the engine lists `edit_expand`.
 */
import { derived, get, writable } from 'svelte/store';
import { isEmpty, NO_SIDES, type Shape, type Sides } from './expand';

/** The sides to add, by media id. A photo without an entry has no expansion. */
export const expandSides = writable<Record<string, Sides>>({});
/** The media id whose expand bar is open on the viewer, or null. */
export const expandOpenFor = writable<string | null>(null);
export const expandShape = writable<Shape>('free');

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

export function clearExpand(mediaId: string): void {
  setExpand(mediaId, NO_SIDES);
  if (get(expandOpenFor) === mediaId) expandOpenFor.set(null);
}

export function openExpand(mediaId: string): void {
  expandOpenFor.set(mediaId);
}

export function closeExpand(): void {
  expandOpenFor.set(null);
}

/** The sides set for a photo, or undefined. */
export const expandFor = (mediaId: string | undefined) =>
  derived(expandSides, (all) => (mediaId ? all[mediaId] : undefined));

/**
 * The new size of the Expand job that runs, or null: the status bar's second line names it
 * ("Expand to 5333 × 3000 · step 2 of 4"). Set by the app while such a job is the active one.
 */
export const expandRun = writable<{ width: number; height: number } | null>(null);

export function setExpandRun(run: { width: number; height: number } | null): void {
  expandRun.set(run);
}
