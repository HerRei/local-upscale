import { get } from 'svelte/store';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import * as api from './api';
import { demoSnapshot } from './demo';
import { searchOf } from './foundMarks';
import { commit, emptyHistory, paintKey, undo, type RepairStroke } from './maskPaint';
import { createPaintSession } from './paintSession';
import { textSearchState } from './textLines';
import type { FoundMark, FoundSummary, MediaItem, TextLines } from './types';

vi.mock('./api', () => ({
  findMarks: vi.fn(),
  getFoundMarks: vi.fn(),
  getFoundMask: vi.fn(),
  getStepStrokes: vi.fn(),
  setStepStrokes: vi.fn(),
  textDetect: vi.fn(),
}));

function photo(id: string): MediaItem {
  return {
    id,
    path: `/${id}.png`,
    name: `${id}.png`,
    kind: 'image',
    width: 800,
    height: 600,
    frame_count: 1,
    fps: 0,
    duration_seconds: 0,
    preview_data_url: '',
    probe_status: 'ready',
    error: '',
    selected: true,
  };
}

const first = photo('first');
const second = photo('second');
const stroke: RepairStroke = { mode: 'paint', size: 12, points: [10, 20, 30, 40] };
const repair = { kind: 'repair' } as const;
const remove = { kind: 'remove' } as const;
const area = { kind: 'area', step: 'noise', label: 'Noise' } as const;

function deferred<T>() {
  let finish!: (value: T) => void;
  let fail!: (error: unknown) => void;
  const promise = new Promise<T>((resolve, reject) => {
    finish = resolve;
    fail = reject;
  });
  return { fail, finish, promise };
}

function setup() {
  const snapshot = { ...demoSnapshot(), media: [first, second] };
  const showPatchStep = vi.fn();
  const app: ReturnType<Parameters<typeof createPaintSession>[0]['read']> = {
    snapshot,
    settings: snapshot.settings,
    selectedImage: first,
    settingsLocked: false,
    paintClosedHere: false,
    editMaskOpen: true,
    editMasked: false,
    repairOpen: true,
    removeEntry: undefined,
    removeGan: undefined,
    removeGenerativeInstalled: false,
    openPaint: emptyHistory(),
    removePreviewBlocked: '',
    textEntry: undefined,
    textOffered: true,
    textSensitivity: 0.5,
    mainTab: 'preview',
    previewPane: { showPatchStep },
    patchOn: false,
  };
  const callbacks = {
    refresh: vi.fn(async () => {}),
    reportError: vi.fn(),
    updateSettings: vi.fn(),
    onMainTab: vi.fn(() => (app.mainTab = 'preview')),
    onPage: vi.fn(),
    onPatchOpener: vi.fn(),
  };
  const session = createPaintSession({ read: () => app, ...callbacks });
  return { app, callbacks, session, showPatchStep };
}

describe('createPaintSession', () => {
  beforeEach(() => {
    vi.resetAllMocks();
    vi.useFakeTimers();
    vi.mocked(api.getStepStrokes).mockResolvedValue([]);
    vi.mocked(api.setStepStrokes).mockResolvedValue();
  });

  afterEach(() => vi.useRealTimers());

  it('saves the previous target and photo while keeping each history and target brush', async () => {
    const { app, callbacks, session } = setup();
    await session.paintRepair();
    const history = commit(emptyHistory(), [stroke]);
    session.setPaintSize(36);
    session.paintChanged(history);
    await session.paintRemove();

    expect(api.setStepStrokes).toHaveBeenCalledWith(first.id, 'repair', [stroke]);
    expect(get(session.paintTarget)).toEqual(remove);
    expect(get(session.paintHistories)[paintKey(repair, first.id)]).toEqual(history);
    expect(get(session.paintBrush)).not.toBe(36);

    await session.paintRepair();
    expect(get(session.paintBrush)).toBe(36);
    session.paintChanged(history);
    app.selectedImage = second;
    session.followPaintedPhoto(second.id, app.snapshot.media);
    await vi.advanceTimersByTimeAsync(0);

    expect(api.setStepStrokes).toHaveBeenCalledTimes(2);
    expect(api.getStepStrokes).toHaveBeenLastCalledWith(second.id, 'repair');
    expect(get(session.paintHistories)[paintKey(repair, second.id)].strokes).toEqual([]);
    expect(callbacks.onPage).toHaveBeenNthCalledWith(3, 'preview');
  });

  it('clears a loaded area and saves the restored strokes when the user undoes it', async () => {
    const { session } = setup();
    vi.mocked(api.getStepStrokes).mockResolvedValueOnce([stroke]);
    await session.paintArea(area.step, area.label);
    await session.clearArea(area.step);

    const history = get(session.paintHistories)[paintKey(area, first.id)];
    expect(history.strokes).toEqual([]);
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, area.step, []);

    session.paintChanged(undo(history));
    await vi.advanceTimersByTimeAsync(299);
    expect(api.setStepStrokes).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, area.step, [stroke]);
  });

  it('updates the Remove objects method and previews the last paint after saving', async () => {
    const { app, callbacks, session, showPatchStep } = setup();
    app.removeEntry = { step: 'remove', params: { strength: 2 } };
    app.settings = { ...app.settings, step_stages: [app.removeEntry, { step: 'noise' }] };
    expect(session.removeFillBlocked('gan')).toBe('Not available in this engine.');
    session.chooseRemoveMethod('classic');
    expect(callbacks.updateSettings).toHaveBeenCalledWith({
      step_stages: [
        { step: 'remove', params: { strength: 2, remove_method: 'classic' } },
        { step: 'noise' },
      ],
    });

    vi.mocked(api.getStepStrokes).mockResolvedValueOnce([stroke]);
    await session.paintRemove();
    app.openPaint = get(session.paintHistories)[paintKey(remove, first.id)];
    app.removePreviewBlocked = 'Available when the job finishes.';
    await session.previewRemoval();
    expect(showPatchStep).not.toHaveBeenCalled();
    expect(get(session.paintTarget)).toEqual(remove);

    app.removePreviewBlocked = '';
    await session.previewRemoval();
    expect(api.setStepStrokes).toHaveBeenCalledWith(first.id, 'remove', [stroke]);
    expect(get(session.paintTarget)).toBeNull();
    expect(showPatchStep).toHaveBeenCalledWith('remove', { x: 20, y: 30 });
  });

  it('opens the preview tab before calling the pane and records only a patch that opened', async () => {
    const { app, callbacks, session, showPatchStep } = setup();
    app.mainTab = 'compare';
    const opening = session.seeFixOnPhoto('sharpen');
    expect(callbacks.onMainTab).toHaveBeenCalledWith('preview');
    expect(showPatchStep).not.toHaveBeenCalled();
    expect(callbacks.onPage).not.toHaveBeenCalled();
    await opening;

    expect(callbacks.onPage).toHaveBeenCalledWith('preview');
    expect(showPatchStep).toHaveBeenCalledWith('sharpen');
    expect(callbacks.onPatchOpener).not.toHaveBeenCalled();
    showPatchStep.mockImplementation(() => (app.patchOn = true));
    await session.seeFixOnPhoto('sharpen');
    expect(callbacks.onMainTab).toHaveBeenCalledTimes(1);
    expect(callbacks.onPatchOpener).toHaveBeenCalledWith('sharpen');
  });

  it('holds a photo’s latest strokes until Find marks answers, including after Done', async () => {
    const { callbacks, session } = setup();
    const answer = deferred<FoundSummary>();
    vi.mocked(api.findMarks).mockReturnValueOnce(answer.promise);
    await session.paintRepair();
    session.setFindSensitivity(0.6);
    const finding = session.findMarksOpen();
    await session.findMarksOpen();
    expect(api.findMarks).toHaveBeenCalledExactlyOnceWith(first.id, 0.6);

    session.paintChanged(commit(emptyHistory(), [stroke]));
    await vi.advanceTimersByTimeAsync(300);
    expect(api.setStepStrokes).not.toHaveBeenCalled();
    expect(searchOf(get(session.searches), first.id).status).toBe('searching');

    const latest = { ...stroke, size: 32 };
    session.paintChanged(commit(emptyHistory(), [latest]));
    await session.endPainting(false);
    expect(api.setStepStrokes).not.toHaveBeenCalled();

    answer.finish({ count: 8, marks: [], seconds: 1, rev: 1, marks_per_megapixel: 20, many: true });
    await finding;
    expect(api.setStepStrokes).toHaveBeenCalledExactlyOnceWith(first.id, 'repair', [latest]);
    expect(searchOf(get(session.searches), first.id)).toEqual({
      status: 'idle',
      many: true,
      message: '',
    });
    expect(get(session.answeredSearches).has(first.id)).toBe(true);
    expect(callbacks.refresh).toHaveBeenCalledTimes(2);
  });

  it('drops a found mask for a photo or revision that is no longer shown', async () => {
    const { session } = setup();
    const earlier = deferred<string>();
    const boxes: FoundMark[] = [[1, 2, 3, 4, 0, 4]];
    vi.mocked(api.getFoundMask)
      .mockReturnValueOnce(earlier.promise)
      .mockResolvedValueOnce('current');
    vi.mocked(api.getFoundMarks).mockResolvedValueOnce([]).mockResolvedValueOnce(boxes);

    const pending = session.loadFoundMask(`${first.id}:1`);
    await session.loadFoundMask(`${second.id}:3`);
    earlier.finish('stale');
    await pending;
    expect(get(session.foundMask)).toBe('current');
    expect(get(session.foundBoxes)).toEqual(boxes);

    await session.loadFoundMask('');
    expect(get(session.foundMask)).toBe('');
    expect(get(session.foundBoxes)).toEqual([]);
  });

  it('keeps text detections by sensitivity and retries a failed detection', async () => {
    const { app, callbacks, session } = setup();
    const lines: TextLines = { lines: [[1, 2, 3, 2, 3, 4, 1, 4]], width: 800, height: 600 };
    vi.mocked(api.textDetect)
      .mockResolvedValueOnce(lines)
      .mockRejectedValueOnce(new Error('Try again'))
      .mockResolvedValueOnce(lines);

    await session.paintText();
    await session.ensureTextLines(first.id, 0.5);
    expect(api.textDetect).toHaveBeenCalledExactlyOnceWith(first.id, 0.5);

    session.setTextSensitivity(0.75);
    await vi.advanceTimersByTimeAsync(0);
    expect(callbacks.updateSettings).toHaveBeenLastCalledWith({
      step_stages: [{ step: 'text', params: { text_sensitivity: 0.75 } }],
    });
    expect(textSearchState(get(session.textLines), first.id, 0.75)).toEqual({
      status: 'failed',
      message: 'Try again',
    });
    await session.ensureTextLines(first.id, 0.75, true);
    expect(textSearchState(get(session.textLines), first.id, 0.75)).toEqual({
      status: 'found',
      result: lines,
    });

    app.textEntry = { step: 'text', params: { text_sensitivity: 0.75 } };
    session.setTextSensitivity(0.5);
    expect(api.textDetect).toHaveBeenCalledTimes(3);
    expect(callbacks.updateSettings).toHaveBeenLastCalledWith({ step_stages: [{ step: 'text' }] });
  });

  it('clears edit-mask hover when the photo changes and lets the mask linger after Done', async () => {
    const { app, session } = setup();
    await session.paintArea('edit', 'Edit');
    app.editMasked = true;
    session.showEditMask(true);
    expect(get(session.editMaskHover)).toBe(true);
    await session.endPainting(false);
    expect(get(session.editMaskLinger)).toBe(true);

    session.resetEditMask(second.id, true, get(session.editMaskLingerTimer));
    expect(get(session.lastEditMaskMediaId)).toBe(second.id);
    expect(get(session.editMaskHover)).toBe(false);
    await vi.advanceTimersByTimeAsync(899);
    expect(get(session.editMaskLinger)).toBe(true);
    await vi.advanceTimersByTimeAsync(1);
    expect(get(session.editMaskLinger)).toBe(false);
  });

  it('waits for an in-flight save after its debounce timer disappears, reports rejection, and retries with latest strokes', async () => {
    const { callbacks, session } = setup();
    const firstWrite = deferred<void>();
    vi.mocked(api.setStepStrokes).mockReturnValueOnce(firstWrite.promise).mockResolvedValueOnce();

    await session.paintArea('edit', 'Edit');
    const firstHistory = commit(emptyHistory(), [stroke]);
    session.paintChanged(firstHistory);

    // Let the 300 ms debounce timer expire so the save is in flight and its timer is gone.
    await vi.advanceTimersByTimeAsync(300);
    expect(api.setStepStrokes).toHaveBeenCalledTimes(1);

    let flushed = false;
    const flushPromise = session.savePaints([first.id]).then((result) => {
      flushed = true;
      return result;
    });
    await Promise.resolve();
    await Promise.resolve();
    expect(flushed).toBe(false);

    firstWrite.fail(new Error('Disk full'));
    const failedResult = await flushPromise;
    expect(flushed).toBe(true);
    expect(failedResult).toMatchObject({ ok: false });
    expect(callbacks.reportError).toHaveBeenCalledWith(
      'Could not keep the marks',
      expect.objectContaining({ message: 'Disk full' }),
    );

    // Retry after adding a newer stroke persists the latest strokes and succeeds.
    const latestStroke: RepairStroke = { ...stroke, size: 28 };
    session.paintChanged(commit(firstHistory, [stroke, latestStroke]));
    const retryResult = await session.savePaints([first.id]);
    expect(retryResult).toMatchObject({ ok: true });
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, 'edit', [stroke, latestStroke]);
  });

  it('serializes newer edits during an in-flight save and flushes every revision', async () => {
    const { session } = setup();
    const firstWrite = deferred<void>();
    const secondWrite = deferred<void>();
    vi.mocked(api.setStepStrokes)
      .mockReturnValueOnce(firstWrite.promise)
      .mockReturnValueOnce(secondWrite.promise);

    await session.paintRepair();
    const firstHistory = commit(emptyHistory(), [stroke]);
    session.paintChanged(firstHistory);
    await vi.advanceTimersByTimeAsync(300);
    expect(api.setStepStrokes).toHaveBeenCalledTimes(1);

    const secondStroke: RepairStroke = { ...stroke, size: 24 };
    session.paintChanged(commit(firstHistory, [stroke, secondStroke]));
    const flushPromise = session.savePaints([first.id]);

    // Must not start a second concurrent write before the first settles.
    await Promise.resolve();
    expect(api.setStepStrokes).toHaveBeenCalledTimes(1);

    firstWrite.finish();
    await vi.waitFor(() => expect(api.setStepStrokes).toHaveBeenCalledTimes(2));
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, 'repair', [stroke, secondStroke]);

    secondWrite.finish();
    expect(await flushPromise).toMatchObject({ ok: true });
  });

  it('serializes concurrent flushes of the same dirty revision', async () => {
    const { session } = setup();
    const firstWrite = deferred<void>();
    const secondWrite = deferred<void>();
    let outstanding = 0;
    let maxOutstanding = 0;
    vi.mocked(api.setStepStrokes).mockImplementation(async () => {
      outstanding += 1;
      maxOutstanding = Math.max(maxOutstanding, outstanding);
      await (vi.mocked(api.setStepStrokes).mock.calls.length === 1 ? firstWrite : secondWrite)
        .promise;
      outstanding -= 1;
    });

    await session.paintRepair();
    const firstHistory = commit(emptyHistory(), [stroke]);
    session.paintChanged(firstHistory);
    await vi.advanceTimersByTimeAsync(300);

    const secondStroke = { ...stroke, size: 24 };
    session.paintChanged(commit(firstHistory, [stroke, secondStroke]));
    const firstFlush = session.savePaints([first.id]);
    const secondFlush = session.savePaints([first.id]);

    firstWrite.finish();
    await vi.advanceTimersByTimeAsync(0);
    secondWrite.finish();
    expect(await Promise.all([firstFlush, secondFlush])).toEqual([
      { ok: true, held: false },
      { ok: true, held: false },
    ]);
    expect(api.setStepStrokes).toHaveBeenCalledTimes(2);
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, 'repair', [stroke, secondStroke]);
    expect(maxOutstanding).toBe(1);
  });

  it('waits for all writes when two flushes overlap and painting adds a third revision', async () => {
    const { session } = setup();
    const writes: Array<{ strokes: RepairStroke[]; finish: () => void }> = [];
    let outstanding = 0;
    let persisted: RepairStroke[] = [];
    vi.mocked(api.setStepStrokes).mockImplementation(async (_id, _step, strokes) => {
      const write = deferred<void>();
      writes.push({ strokes, finish: write.finish });
      outstanding += 1;
      await write.promise;
      persisted = strokes;
      outstanding -= 1;
    });

    await session.paintRepair();
    const firstHistory = commit(emptyHistory(), [stroke]);
    session.paintChanged(firstHistory);
    await vi.advanceTimersByTimeAsync(300);

    const secondStroke = { ...stroke, size: 24 };
    const secondHistory = commit(firstHistory, [stroke, secondStroke]);
    session.paintChanged(secondHistory);
    const finishFlush = (result: { ok: boolean }) => ({ result, outstanding, persisted });
    const firstFlush = session.savePaints([first.id]).then(finishFlush);
    const secondFlush = session.savePaints([first.id]).then(finishFlush);

    writes[0].finish();
    await vi.advanceTimersByTimeAsync(0);
    const revisionTwoWrites = writes.slice(1);
    expect(revisionTwoWrites.length).toBeGreaterThan(0);

    const thirdStroke = { ...stroke, size: 36 };
    const latest = [stroke, secondStroke, thirdStroke];
    session.paintChanged(commit(secondHistory, latest));

    // Resolve the most recent revision-two write first. Any duplicate must still be awaited.
    revisionTwoWrites.at(-1)!.finish();
    await vi.advanceTimersByTimeAsync(0);
    const revisionThree = writes.at(-1)!;
    expect(revisionThree.strokes).toEqual(latest);
    revisionThree.finish();
    await vi.advanceTimersByTimeAsync(0);
    for (const duplicate of revisionTwoWrites.slice(0, -1)) duplicate.finish();
    await vi.advanceTimersByTimeAsync(0);

    const results = await Promise.all([firstFlush, secondFlush]);
    expect(persisted).toEqual(latest);
    expect(results).toEqual([
      { result: { ok: true, held: false }, outstanding: 0, persisted: latest },
      { result: { ok: true, held: false }, outstanding: 0, persisted: latest },
    ]);
  });

  it('keeps a failed background save dirty after switching photos without blocking another photo', async () => {
    const { app, callbacks, session } = setup();
    vi.mocked(api.setStepStrokes)
      .mockRejectedValueOnce(new Error('SQLite busy'))
      .mockResolvedValueOnce();

    await session.paintRepair();
    session.paintChanged(commit(emptyHistory(), [stroke]));

    // Switching photos triggers a background save for `first` which fails without an unhandled rejection.
    app.selectedImage = second;
    session.followPaintedPhoto(second.id, app.snapshot.media);
    await vi.advanceTimersByTimeAsync(0);
    expect(callbacks.reportError).toHaveBeenCalledTimes(1);

    // Starting only `second` is unaffected by `first`'s failed save.
    expect(await session.savePaints([second.id])).toMatchObject({ ok: true });
    expect(api.setStepStrokes).toHaveBeenCalledTimes(1);

    // Flushing `first` retries its dirty strokes and succeeds.
    expect(await session.savePaints([first.id])).toMatchObject({ ok: true });
    expect(api.setStepStrokes).toHaveBeenCalledTimes(2);
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, 'repair', [stroke]);
  });

  it('reports unsuccessful flush for search-held marks until Find marks finishes', async () => {
    const { session } = setup();
    const answer = deferred<FoundSummary>();
    vi.mocked(api.findMarks).mockReturnValueOnce(answer.promise);

    await session.paintRepair();
    const finding = session.findMarksOpen();
    session.paintChanged(commit(emptyHistory(), [stroke]));

    const heldResult = await session.savePaints([first.id]);
    expect(heldResult).toMatchObject({ ok: false, held: true });
    expect(api.setStepStrokes).not.toHaveBeenCalled();

    answer.finish({ count: 1, marks: [], seconds: 1, rev: 1, marks_per_megapixel: 2, many: false });
    await finding;
    expect(api.setStepStrokes).toHaveBeenCalledExactlyOnceWith(first.id, 'repair', [stroke]);
    expect(await session.savePaints([first.id])).toMatchObject({ ok: true });
  });

  it('waits for and retries failed mask clears for both loaded and unloaded histories', async () => {
    const { session } = setup();
    const unloadedClear = deferred<void>();
    vi.mocked(api.setStepStrokes)
      .mockReturnValueOnce(unloadedClear.promise)
      .mockResolvedValueOnce();

    // Unloaded history clear: flush must wait and report failure, then retry clears [].
    const clearingUnloaded = session.clearArea('edit');
    let unloadedFlushed = false;
    const flushUnloaded = session.savePaints([first.id]).then((result) => {
      unloadedFlushed = true;
      return result;
    });
    await Promise.resolve();
    expect(unloadedFlushed).toBe(false);

    unloadedClear.fail(new Error('Clear failed'));
    await clearingUnloaded;
    expect(await flushUnloaded).toMatchObject({ ok: false });
    expect(await session.savePaints([first.id])).toMatchObject({ ok: true });
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, 'edit', []);

    // Loaded history clear: failed clear stays dirty and retries [].
    vi.mocked(api.getStepStrokes).mockResolvedValueOnce([stroke]);
    await session.paintArea(area.step, area.label);
    vi.mocked(api.setStepStrokes)
      .mockRejectedValueOnce(new Error('Clear failed again'))
      .mockResolvedValueOnce();
    await session.clearArea(area.step);
    expect(await session.savePaints([first.id])).toMatchObject({ ok: true });
    expect(api.setStepStrokes).toHaveBeenLastCalledWith(first.id, area.step, []);
  });
});
