import type { AppSnapshot, JobRecord, MediaItem } from './types';

/** Items of the media or job list that are new or changed, and the order when it changed. */
export interface ListChanges<T> {
  order?: string[];
  items: T[];
}

/**
 * The host's answer to `get_snapshot_changes` (src-tauri/src/snapshot_changes.rs): the state at
 * `revision` as the changes since `since`, or whole when `full`.
 */
export interface SnapshotChanges {
  revision: number;
  since: number;
  full: boolean;
  sections: Partial<Omit<AppSnapshot, 'media' | 'jobs'>>;
  removed?: string[];
  media?: ListChanges<MediaItem>;
  jobs?: ListChanges<JobRecord>;
  /** The host's awake clock at this answer, outside the state (it never moves the revision). */
  awake_seconds?: number;
}

function mergeList<T extends { id: string }>(
  previous: T[],
  changes: ListChanges<T> | undefined,
): T[] | undefined {
  if (!changes) return previous;
  const byId = new Map<string, T>();
  for (const item of previous) byId.set(item.id, item);
  for (const item of changes.items) byId.set(item.id, item);
  const order = changes.order ?? previous.map((item) => item.id);
  const merged: T[] = [];
  for (const id of order) {
    const item = byId.get(id);
    // An id without an item means the answer does not fit this copy.
    if (!item) return undefined;
    merged.push(item);
  }
  return merged;
}

/**
 * The state the answer describes, built on `base` (the state at `changes.since`). Parts the
 * answer leaves out keep their objects, so the window can tell by identity what did not change.
 * Undefined when the answer does not fit `base`.
 */
export function applySnapshotChanges(
  base: AppSnapshot | undefined,
  changes: SnapshotChanges,
): AppSnapshot | undefined {
  if (changes.full) {
    const media = mergeList<MediaItem>([], changes.media);
    const jobs = mergeList<JobRecord>([], changes.jobs);
    if (!media || !jobs) return undefined;
    return { ...(changes.sections as AppSnapshot), media, jobs };
  }
  if (!base) return undefined;
  const media = mergeList(base.media, changes.media);
  const jobs = mergeList(base.jobs, changes.jobs);
  if (!media || !jobs) return undefined;
  const next = { ...base, ...changes.sections, media, jobs } as AppSnapshot;
  for (const key of changes.removed ?? []) delete (next as unknown as Record<string, unknown>)[key];
  return next;
}

/** How many recent host states are kept to merge answers onto; refreshes can overlap. */
const KEPT = 8;

/**
 * The host's recent states by revision. Each answer is merged onto the state it was computed
 * from, so two refreshes that overlap both apply cleanly.
 */
export class SnapshotTracker {
  private states = new Map<number, AppSnapshot>();
  /** The newest revision the window holds; the next request asks for changes since it. */
  latest = 0;

  /** The host state after `changes`, or undefined when its base is no longer kept. */
  accept(changes: SnapshotChanges): AppSnapshot | undefined {
    // A revision names one state, so one the window holds keeps its object: answers that
    // overlap, or that find nothing new, do not look like changes.
    const known = this.states.get(changes.revision);
    if (known) return known;
    const state = applySnapshotChanges(
      changes.full ? undefined : this.states.get(changes.since),
      changes,
    );
    if (!state) return undefined;
    this.states.set(changes.revision, state);
    if (changes.revision > this.latest) this.latest = changes.revision;
    while (this.states.size > KEPT) {
      const oldest = Math.min(...this.states.keys());
      this.states.delete(oldest);
    }
    return state;
  }

  reset(): void {
    this.states.clear();
    this.latest = 0;
  }
}
