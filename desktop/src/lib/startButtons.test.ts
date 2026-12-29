import { describe, expect, it } from 'vitest';
import { startButtonFor, startExtras, type StartView } from './startButtons';

const none = { stages: [], bytes: 0, left: {} };
const view = (part: Partial<StartView> = {}): StartView => ({
  selectedKind: 'image',
  taskKind: 'image',
  offerAll: true,
  allCount: 3,
  asksFolder: false,
  starting: false,
  running: false,
  exclusive: false,
  preparing: false,
  addOneDisabled: false,
  addOneTitle: 'queues one',
  addAllDisabled: false,
  addAllTitle: 'queues all',
  scopeChoice: true,
  canStartOne: true,
  canPrepareOne: false,
  oneTitle: '',
  startBlockReason: 'blocked one',
  canStartAll: true,
  canPrepareAll: false,
  allTitle: '',
  allBlockReason: 'blocked all',
  canStart: true,
  canPrepare: false,
  singleHint: '',
  startAfterOffer: false,
  startAfterArmed: false,
  downloads: { ...none, bytes: 5_000_000 },
  allDownloads: { ...none, bytes: 9_000_000 },
  editRestCount: 0,
  canStartRest: false,
  editSeed: 42,
  tryAnotherSeed: null,
  ...part,
});

describe('startButtonFor', () => {
  const states: Record<string, Partial<StartView>> = {
    idle: {},
    'one file': { scopeChoice: false },
    'download first': { canPrepareOne: true, canPrepareAll: true },
    'one file, download first': { scopeChoice: false, canPrepare: true },
    'model downloading': { scopeChoice: false, startAfterOffer: true },
    'armed for the download': { scopeChoice: false, startAfterOffer: true, startAfterArmed: true },
    preparing: { preparing: true },
    starting: { starting: true },
    running: { running: true },
    benchmark: { exclusive: true },
    blocked: { canStartOne: false, canStartAll: false },
  };
  it.each(Object.keys(states))('keeps both names: %s', (name) => {
    expect(startButtonFor(view(states[name]), 'one').label).toBe('Process this image');
    expect(startButtonFor(view(states[name]), 'all').label).toBe('Process all images');
  });

  it('names what it takes: the open file, the files of the task', () => {
    const clip = view({ selectedKind: 'video', taskKind: 'video' });
    expect(startButtonFor(clip, 'one').label).toBe('Process this video');
    expect(startButtonFor(clip, 'all').label).toBe('Process all videos');
    expect(startButtonFor(view({ asksFolder: true }), 'one').label).toBe('Process this image…');
  });

  it('adds to the queue while jobs run', () => {
    const running = view({ running: true, addOneDisabled: true, addOneTitle: 'already queued' });
    expect(startButtonFor(running, 'one')).toMatchObject({
      press: 'add',
      disabled: true,
      title: 'already queued',
    });
    expect(startButtonFor(running, 'all')).toMatchObject({ press: 'add', disabled: false });
  });

  it('takes no second press while the first one is starting', () => {
    for (const part of [{ starting: true }, { exclusive: true }, { preparing: true }]) {
      expect(startButtonFor(view(part), 'one').disabled).toBe(true);
      expect(startButtonFor(view(part), 'all').disabled).toBe(true);
    }
  });

  it('says the download of its own scope beside the button', () => {
    const first = view({ canPrepareOne: true, canPrepareAll: true });
    expect(startButtonFor(first, 'one').note).toBe('Downloads 5 MB first.');
    expect(startButtonFor(first, 'all').note).toBe('Downloads 9 MB first.');
    expect(startButtonFor(view(), 'one').note).toBe('');
    expect(startButtonFor(first, 'one').noteShort).toBe('↓ 5 MB');
    expect(startButtonFor(first, 'all').noteShort).toBe('↓ 9 MB');
    expect(startButtonFor(view(), 'all').noteShort).toBe('');
  });

  it('gives the reason when it cannot start', () => {
    const blocked = view({ canStartOne: false, canStartAll: false });
    expect(startButtonFor(blocked, 'one')).toMatchObject({ disabled: true, title: 'blocked one' });
    expect(startButtonFor(blocked, 'all')).toMatchObject({ disabled: true, title: 'blocked all' });
  });

  it('is a toggle only while the model downloads', () => {
    const waiting = { scopeChoice: false, startAfterOffer: true };
    expect(startButtonFor(view(waiting), 'one')).toMatchObject({ press: 'arm', pressed: false });
    expect(startButtonFor(view({ ...waiting, startAfterArmed: true }), 'one')).toMatchObject({
      pressed: true,
      note: 'Starts when downloaded',
    });
    expect(startButtonFor(view(), 'one').pressed).toBeUndefined();
  });

  it('offers the extra buttons only while nothing runs or starts', () => {
    const both = { editRestCount: 3, tryAnotherSeed: 7 };
    expect(startExtras(view(both))).toEqual({ rest: true, another: true });
    expect(startExtras(view())).toEqual({ rest: false, another: false });
    for (const busy of ['running', 'starting', 'exclusive', 'preparing'] as const)
      expect(startExtras(view({ ...both, [busy]: true }))).toEqual({ rest: false, another: false });
  });
});
