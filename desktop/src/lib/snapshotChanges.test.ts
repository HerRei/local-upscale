import { describe, expect, it } from 'vitest';

import { demoSnapshot } from './demo';
import { applySnapshotChanges, SnapshotTracker, type SnapshotChanges } from './snapshotChanges';
import type { AppSnapshot, MediaItem } from './types';

function whole(state: AppSnapshot, revision: number): SnapshotChanges {
  const { media, jobs, ...sections } = structuredClone(state);
  return {
    revision,
    since: 0,
    full: true,
    sections,
    media: { order: media.map((item) => item.id), items: media },
    jobs: { order: jobs.map((job) => job.id), items: jobs },
  };
}

function withMedia(count: number): AppSnapshot {
  const state = demoSnapshot();
  const template = state.media[0];
  state.media = Array.from({ length: count }, (_, index) => ({
    ...structuredClone(template),
    id: `m${index}`,
    name: `photo-${index}.jpg`,
    selected: index === 0,
  })) as MediaItem[];
  return state;
}

describe('the host state as changes', () => {
  it('rebuilds the whole state from a full answer', () => {
    const state = withMedia(3);
    expect(applySnapshotChanges(undefined, whole(state, 1))).toEqual(state);
  });

  it('keeps unchanged parts and items by identity and replaces only what changed', () => {
    const tracker = new SnapshotTracker();
    const first = tracker.accept(whole(withMedia(4), 1))!;
    const selected = { ...first.media[2], selected: true };
    const unselected = { ...first.media[0], selected: false };
    const next = tracker.accept({
      revision: 2,
      since: 1,
      full: false,
      sections: {},
      media: { items: [unselected, selected] },
    })!;
    expect(next).not.toBe(first);
    expect(next.catalog).toBe(first.catalog);
    expect(next.runtime).toBe(first.runtime);
    expect(next.jobs).toBe(first.jobs);
    expect(next.media.map((item) => item.selected)).toEqual([false, false, true, false]);
    expect(next.media[1]).toBe(first.media[1]);
    expect(next.media[3]).toBe(first.media[3]);
    expect(tracker.latest).toBe(2);
  });

  it('follows a new order, drops removed items and names removed parts', () => {
    const tracker = new SnapshotTracker();
    const start = withMedia(3);
    start.gpu_download_notice = 'Download the GPU engine';
    const first = tracker.accept(whole(start, 1))!;
    const added = { ...first.media[0], id: 'm9', selected: false };
    const next = tracker.accept({
      revision: 2,
      since: 1,
      full: false,
      sections: {},
      removed: ['gpu_download_notice'],
      media: { order: ['m9', 'm2', 'm0'], items: [added] },
    })!;
    expect(next.media.map((item) => item.id)).toEqual(['m9', 'm2', 'm0']);
    expect(next.media[1]).toBe(first.media[2]);
    expect('gpu_download_notice' in next).toBe(false);
    expect(first.gpu_download_notice).toBe('Download the GPU engine');
  });

  it('merges overlapping answers onto the state each was computed from', () => {
    const tracker = new SnapshotTracker();
    const first = tracker.accept(whole(withMedia(2), 1))!;
    const runtime = { ...first.runtime, progress: 40 };
    tracker.accept({ revision: 2, since: 1, full: false, sections: { runtime } });
    // A second refresh asked from revision 1 before the first answer arrived.
    const later = tracker.accept({
      revision: 3,
      since: 1,
      full: false,
      sections: { runtime: { ...runtime, progress: 60 } },
    })!;
    expect(later.runtime.progress).toBe(60);
    expect(tracker.latest).toBe(3);
  });

  it('answers the same object when the host has nothing new', () => {
    const tracker = new SnapshotTracker();
    const first = tracker.accept(whole(withMedia(2), 1))!;
    expect(tracker.accept({ revision: 1, since: 1, full: false, sections: {} })).toBe(first);
  });

  it('cannot apply changes to a state it no longer holds', () => {
    const tracker = new SnapshotTracker();
    tracker.accept(whole(withMedia(1), 1));
    for (let revision = 2; revision < 12; revision += 1) {
      tracker.accept({ revision, since: revision - 1, full: false, sections: {} });
    }
    expect(tracker.accept({ revision: 12, since: 1, full: false, sections: {} })).toBeUndefined();
    // An item the window never saw cannot be placed either.
    expect(
      tracker.accept({
        revision: 13,
        since: 11,
        full: false,
        sections: {},
        media: { order: ['unknown'], items: [] },
      }),
    ).toBeUndefined();
  });
});
