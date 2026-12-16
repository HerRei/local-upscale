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
  const promise = new Promise<T>((resolve) => (finish = resolve));
  return { finish, promise };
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
});
