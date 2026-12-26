import { tick } from 'svelte';
import { get, readonly, writable } from 'svelte/store';
import * as api from './api';
import { translate } from './i18n';
import { plainError } from './plainError';
import type { PatchStepId } from './enhancePanel';
import { TEXT_STEP } from './finishRows';
import { fillBlock, REMOVE_STEP, type RemoveMethod } from './fixRows';
import {
  answerSearch,
  DEFAULT_SENSITIVITY,
  failSearch,
  idleSearches,
  searchOf,
  startSearch,
} from './foundMarks';
import {
  commit,
  defaultBrushSize,
  EDIT_MASK_STEP,
  emptyHistory,
  lastPaintCentre,
  paintKey,
  roomFor,
  targetStep,
  type PaintHistory,
  type PaintTarget,
  type RepairStroke,
} from './maskPaint';
import { withStepStage } from './stepRows';
import {
  answerStampSearch,
  answerTextSearch,
  clearStampSearch,
  DEFAULT_TEXT_SENSITIVITY,
  emptyStampSearches,
  emptyTextLines,
  failStampSearch,
  failTextSearch,
  keptTextLines,
  stampSearchState,
  startStampSearch,
  startTextSearch,
  textSearchState,
  toggleStampOmitted,
} from './textLines';
import type {
  AppSnapshot,
  CatalogModel,
  FoundMark,
  MediaItem,
  StampKind,
  StepStageSelection,
  UiSettings,
} from './types';

interface PaintSessionView {
  snapshot: Pick<AppSnapshot, 'engine' | 'media'>;
  settings: Pick<UiSettings, 'step_stages'>;
  selectedImage: MediaItem | undefined;
  settingsLocked: boolean;
  paintClosedHere: boolean;
  editMaskOpen: boolean;
  editMasked: boolean;
  repairOpen: boolean;
  removeEntry: StepStageSelection | undefined;
  removeGan: CatalogModel | undefined;
  removeGenerativeInstalled: boolean;
  openPaint: PaintHistory;
  removePreviewBlocked: string;
  removeFindOffered?: boolean;
  removeFindDetectorMissing?: boolean;
  textEntry: StepStageSelection | undefined;
  textOffered: boolean;
  textSensitivity: number;
  mainTab: 'preview' | 'compare';
  previewPane:
    { showPatchStep(step: string, centre?: { x: number; y: number } | null): void } | undefined;
  patchOn: boolean;
}

interface PaintSessionOptions {
  /** Read the current App values at the point an action needs them. */
  read: () => PaintSessionView;
  refresh: () => Promise<void>;
  reportError: (title: string, error: unknown) => void;
  updateSettings: (patch: Partial<UiSettings>) => void;
  onMainTab: (tab: 'preview') => void;
  onPage: (page: 'preview') => void;
  onPatchOpener: (step: PatchStepId) => void;
}

export interface PaintFlushResult {
  ok: boolean;
  held: boolean;
  error?: unknown;
}

interface PaintSaveState {
  target: PaintTarget;
  id: string;
  revision: number;
  savedRevision: number;
  timer?: ReturnType<typeof setTimeout>;
  inFlight?: Promise<PaintFlushResult>;
  inFlightRevision?: number;
  held: boolean;
  clearWithoutHistory?: boolean;
}

const PAINT_SAVE_DELAY = 300;

/** Each photo keeps a history per paint target for the window's session. */
export function createPaintSession({
  read,
  refresh,
  reportError,
  updateSettings,
  onMainTab,
  onPage,
  onPatchOpener,
}: PaintSessionOptions) {
  const noPaint = emptyHistory();
  const editMaskTarget: PaintTarget = {
    kind: 'area',
    step: EDIT_MASK_STEP,
    label: translate('statusBar.action.edit'),
  };
  const paintTarget = writable<PaintTarget | null>(null);
  const paintHistories = writable<Record<string, PaintHistory>>({});
  const paintBrush = writable(0);
  let paintingId = '';
  let paintBrushes: Record<string, number> = {};
  /** Dirty revisions, debounce timers, and in-flight writes per `(target, mediaId)`. */
  const paintStates = new Map<string, PaintSaveState>();

  const editMaskHover = writable(false);
  const editMaskLinger = writable(false);
  const editMaskLingerTimer = writable<ReturnType<typeof setTimeout> | undefined>(undefined);
  const lastEditMaskMediaId = writable('');
  let suppressEditMaskFocus = false;

  // Find marks and text lines are kept per photo for the session.
  const searches = writable(idleSearches());
  const findSensitivity = writable(DEFAULT_SENSITIVITY);
  const answeredSearches = writable(new Set<string>());
  const textLines = writable(emptyTextLines());
  const stampSearches = writable(emptyStampSearches());
  const foundMask = writable('');
  const foundBoxes = writable<FoundMark[]>([]);
  const foundMaskKey = writable('');
  const cropGuide = writable<number | null>(null);

  function resetEditMask(
    id: string,
    keepLinger: boolean,
    timer: ReturnType<typeof setTimeout> | undefined,
  ): void {
    lastEditMaskMediaId.set(id);
    editMaskHover.set(false);
    if (!keepLinger) {
      editMaskLinger.set(false);
      clearTimeout(timer);
    }
  }

  function flashEditMask(): void {
    clearTimeout(get(editMaskLingerTimer));
    editMaskLinger.set(true);
    editMaskLingerTimer.set(
      setTimeout(() => {
        editMaskLinger.set(false);
      }, 900),
    );
  }

  function showEditMask(on: boolean): void {
    if (on) {
      if (suppressEditMaskFocus) return;
      editMaskHover.set(true);
      const { selectedImage } = read();
      if (selectedImage?.step_areas?.edit) void loadPaint(editMaskTarget, selectedImage.id);
    } else {
      editMaskHover.set(false);
    }
  }

  function removeFillBlocked(method: RemoveMethod): string {
    const { snapshot, selectedImage, removeGan, removeGenerativeInstalled } = read();
    return fillBlock(method, {
      features: snapshot.engine?.features ?? [],
      ganModel: removeGan,
      generativeInstalled: removeGenerativeInstalled,
      generativeTooLarge: selectedImage?.remove_generative,
    });
  }

  function chooseRemoveMethod(method: RemoveMethod): void {
    const { settings, removeEntry } = read();
    updateSettings({
      step_stages: withStepStage(settings.step_stages, REMOVE_STEP, {
        step: REMOVE_STEP,
        params: { ...removeEntry?.params, remove_method: method },
      }),
    });
  }

  async function previewRemoval(): Promise<void> {
    const { selectedImage: photo, openPaint, removePreviewBlocked } = read();
    const centre = lastPaintCentre(openPaint.strokes);
    if (!photo || !centre || removePreviewBlocked) return;
    const target: PaintTarget = { kind: 'remove' };
    const key = paintKey(target, photo.id);
    const state = getOrCreateState(key, target, photo.id);
    if (!isDirty(state) && !state.inFlight) {
      state.revision += 1;
    }
    const saved = await flushKey(key);
    if (!saved.ok) return;
    await endPainting(false);
    await tick();
    read().previewPane?.showPatchStep(REMOVE_STEP, centre);
  }

  /**
   * Opens painting a target on the open photo, with its strokes from the host. Choosing another
   * target while one is open keeps the first one's paint and ends it.
   */
  async function paint(target: PaintTarget): Promise<void> {
    const {
      selectedImage: photo,
      editMaskOpen,
      repairOpen,
      settingsLocked,
      paintClosedHere,
    } = read();
    const allowed = targetStep(target) === EDIT_MASK_STEP ? editMaskOpen : repairOpen;
    if (!photo || settingsLocked || paintClosedHere || !allowed) return;
    const previous = get(paintTarget);
    if (previous && targetStep(previous) !== targetStep(target)) await endPainting(false);
    const step = targetStep(target);
    if (!paintBrushes[step]) {
      paintBrushes = { ...paintBrushes, [step]: defaultBrushSize(target, photo) };
    }
    paintBrush.set(paintBrushes[step]);
    paintingId = photo.id;
    paintTarget.set(target);
    onPage('preview');
    await loadPaint(target, photo.id);
    if (target.kind === 'text') void ensureTextLines(photo.id, read().textSensitivity);
  }

  async function paintRepair(): Promise<void> {
    await paint({ kind: 'repair' });
  }

  async function paintRemove(): Promise<void> {
    await paint({ kind: 'remove' });
  }

  async function paintText(): Promise<void> {
    await paint({ kind: 'text' });
  }

  async function paintArea(step: string, label: string): Promise<void> {
    await paint({ kind: 'area', step, label });
  }

  /** The open photo's area of a step goes: its strokes are an empty list, which undo can bring back. */
  async function clearArea(step: string): Promise<void> {
    const { selectedImage: photo, settingsLocked } = read();
    if (!photo || settingsLocked) return;
    const target: PaintTarget = { kind: 'area', step, label: '' };
    const key = paintKey(target, photo.id);
    const history = get(paintHistories)[key];
    const state = getOrCreateState(key, target, photo.id);
    state.target = target;
    state.revision += 1;
    clearTimeout(state.timer);
    state.timer = undefined;
    if (history) {
      paintHistories.update((histories) => ({ ...histories, [key]: commit(history, []) }));
      state.clearWithoutHistory = false;
    } else {
      state.clearWithoutHistory = true;
    }
    await persistKey(key);
  }

  async function loadPaint(target: PaintTarget, id: string): Promise<void> {
    const key = paintKey(target, id);
    if (get(paintHistories)[key]) return;
    const revisionBefore = paintStates.get(key)?.revision ?? 0;
    try {
      const strokes = await api.getStepStrokes(id, targetStep(target));
      const histories = get(paintHistories);
      if (!histories[key]) {
        const state = paintStates.get(key);
        const clearedDuringLoad =
          state !== undefined &&
          ((state.clearWithoutHistory && isDirty(state)) ||
            (state.revision > revisionBefore && state.savedRevision >= state.revision));
        const loaded = emptyHistory(strokes);
        paintHistories.set({
          ...histories,
          [key]: clearedDuringLoad ? commit(loaded, []) : loaded,
        });
      }
    } catch (error) {
      void endPainting(false);
      reportError(translate('paint.session.openMarksFailed'), error);
    }
  }

  /** Another photo keeps painting on with its own paint; a removed photo or a video ends it. */
  function followPaintedPhoto(id: string, media: readonly MediaItem[]): void {
    if (id === paintingId) return;
    const previous = paintingId;
    if (!id || !media.some((item) => item.id === previous)) {
      void endPainting(false);
      return;
    }
    const previousTarget = get(paintTarget);
    if (previousTarget) {
      const previousKey = paintKey(previousTarget, previous);
      const state = paintStates.get(previousKey);
      if (state && (state.timer !== undefined || isDirty(state))) {
        clearTimeout(state.timer);
        state.timer = undefined;
        void persistKey(previousKey);
      }
    }
    paintingId = id;
    const target = get(paintTarget);
    if (target) void loadPaint(target, id);
    if (get(paintTarget)?.kind === 'text') void ensureTextLines(id, read().textSensitivity);
  }

  function paintChanged(history: PaintHistory): void {
    const id = read().selectedImage?.id;
    const target = get(paintTarget);
    if (!id || !target) return;
    const key = paintKey(target, id);
    // Until the host's strokes are in, a change would replace them.
    const histories = get(paintHistories);
    if (!histories[key]) return;
    paintHistories.set({ ...histories, [key]: history });
    const state = getOrCreateState(key, target, id);
    state.target = target;
    state.revision += 1;
    state.clearWithoutHistory = false;
    clearTimeout(state.timer);
    state.timer = setTimeout(() => {
      state.timer = undefined;
      void persistKey(key);
    }, PAINT_SAVE_DELAY);
  }

  function setPaintSize(size: number): void {
    paintBrush.set(size);
    const target = get(paintTarget);
    if (target) paintBrushes = { ...paintBrushes, [targetStep(target)]: size };
  }

  async function ensureTextLines(id: string, sensitivity: number, force = false): Promise<void> {
    if (!id || !read().textOffered) return;
    const lines = get(textLines);
    if (!force && keptTextLines(lines, id, sensitivity)) return;
    if (textSearchState(lines, id, sensitivity).status === 'searching') return;
    textLines.set(startTextSearch(lines, id, sensitivity));
    try {
      const answer = await api.textDetect(id, sensitivity);
      textLines.update((current) => answerTextSearch(current, id, sensitivity, answer));
    } catch (error) {
      textLines.update((current) => failTextSearch(current, id, sensitivity, String(error)));
    }
  }

  function setTextSensitivity(value: number): void {
    const { settings, textEntry } = read();
    const entry = textEntry ?? { step: TEXT_STEP };
    const params = { ...entry.params };
    if (Math.abs(value - DEFAULT_TEXT_SENSITIVITY) <= 0.005) {
      delete params.text_sensitivity;
    } else {
      params.text_sensitivity = value;
    }
    updateSettings({
      step_stages: withStepStage(settings.step_stages, TEXT_STEP, {
        step: TEXT_STEP,
        ...(Object.keys(params).length > 0 ? { params } : {}),
      }),
    });
    const { selectedImage } = read();
    if (get(paintTarget)?.kind === 'text' && selectedImage) {
      void ensureTextLines(selectedImage.id, value);
    }
  }

  async function findMarksOpen(): Promise<void> {
    const { selectedImage: photo } = read();
    const current = get(searches);
    if (!photo || searchOf(current, photo.id).status === 'searching') return;
    const id = photo.id;
    searches.set(startSearch(current, id));
    try {
      const answer = await api.findMarks(id, get(findSensitivity));
      searches.update((state) => answerSearch(state, id, answer));
      answeredSearches.update((answered) => new Set(answered).add(id));
      await refresh();
    } catch (error) {
      searches.update((state) => failSearch(state, id, plainError(error).message));
    }
    // What was painted while it looked goes to the host now.
    for (const [key, state] of paintStates) {
      if (state.id === id && state.held) {
        state.held = false;
        clearTimeout(state.timer);
        state.timer = undefined;
        if (isDirty(state)) void persistKey(key);
      }
    }
  }

  async function loadFoundMask(key: string): Promise<void> {
    foundMaskKey.set(key);
    if (!key) {
      foundMask.set('');
      foundBoxes.set([]);
      return;
    }
    try {
      const id = key.slice(0, key.lastIndexOf(':'));
      const [picture, boxes] = await Promise.all([api.getFoundMask(id), api.getFoundMarks(id)]);
      // A late answer for another photo or revision is dropped.
      if (key === get(foundMaskKey)) {
        foundMask.set(picture ?? '');
        foundBoxes.set(boxes);
      }
    } catch (error) {
      if (key === get(foundMaskKey)) {
        foundMask.set('');
        foundBoxes.set([]);
      }
      reportError(translate('paint.session.loadFoundFailed'), error);
    }
  }

  async function stopFind(): Promise<void> {
    try {
      await api.cancelFindMarks();
    } catch (error) {
      reportError(translate('paint.session.stopSearchFailed'), error);
    }
  }

  async function clearFound(): Promise<void> {
    const { selectedImage: photo } = read();
    if (!photo) return;
    try {
      await api.clearFoundMarks(photo.id);
      await refresh();
    } catch (error) {
      reportError(translate('paint.session.clearFoundFailed'), error);
    }
  }

  async function findStampsOpen(kinds: StampKind[]): Promise<void> {
    const { selectedImage: photo, removeFindOffered, removeFindDetectorMissing } = read();
    if (!photo || !removeFindOffered || kinds.length === 0) return;
    const id = photo.id;
    if (stampSearchState(get(stampSearches), id).status === 'searching') return;
    stampSearches.update((current) => startStampSearch(current, id));
    try {
      const answer = await api.findStamps(id, kinds);
      stampSearches.update((current) => answerStampSearch(current, id, answer));
      if (removeFindDetectorMissing) await refresh();
    } catch (error) {
      stampSearches.update((current) => failStampSearch(current, id, plainError(error).message));
    }
  }

  async function stopFindStamps(): Promise<void> {
    try {
      await api.cancelFindStamps();
    } catch (error) {
      reportError(translate('paint.session.stopSearchFailed'), error);
    }
  }

  function toggleStampRegion(index: number): void {
    const { selectedImage: photo } = read();
    if (!photo) return;
    stampSearches.update((current) => toggleStampOmitted(current, photo.id, index));
  }

  function clearFoundStamps(): void {
    const { selectedImage: photo } = read();
    if (!photo) return;
    stampSearches.update((current) => clearStampSearch(current, photo.id));
  }

  function paintOverStamps(strokes: RepairStroke[]): void {
    const { selectedImage: photo, openPaint } = read();
    if (!photo || strokes.length === 0) return;
    let next = openPaint;
    for (const stroke of strokes) {
      if (roomFor(next.strokes, stroke)) {
        next = commit(next, [...next.strokes, stroke]);
      }
    }
    if (next !== openPaint) paintChanged(next);
    stampSearches.update((current) => clearStampSearch(current, photo.id));
  }

  function getOrCreateState(key: string, target: PaintTarget, id: string): PaintSaveState {
    let state = paintStates.get(key);
    if (!state) {
      state = { target, id, revision: 0, savedRevision: 0, held: false };
      paintStates.set(key, state);
    }
    return state;
  }

  function isDirty(state: PaintSaveState): boolean {
    return state.savedRevision < state.revision;
  }

  function resolveStrokes(key: string, state: PaintSaveState): RepairStroke[] | null {
    // A photo taken out of the queue took its paint with it.
    if (!read().snapshot.media.some((media) => media.id === state.id)) return null;
    const history = get(paintHistories)[key];
    if (history) return history.strokes;
    if (state.clearWithoutHistory) return [];
    return null;
  }

  async function sendCurrentRevision(
    key: string,
    state: PaintSaveState,
  ): Promise<PaintFlushResult> {
    // The host takes no paint while it looks for marks on this photo: the strokes wait for it.
    if (searchOf(get(searches), state.id).status === 'searching') {
      state.held = true;
      return { ok: false, held: true };
    }
    state.held = false;
    const strokes = resolveStrokes(key, state);
    if (!strokes) {
      clearTimeout(state.timer);
      state.timer = undefined;
      paintStates.delete(key);
      return { ok: true, held: false };
    }
    const targetRev = state.revision;
    state.inFlightRevision = targetRev;
    let write: Promise<PaintFlushResult> | undefined;
    write = (async (): Promise<PaintFlushResult> => {
      try {
        await api.setStepStrokes(state.id, targetStep(state.target), strokes);
        state.savedRevision = Math.max(state.savedRevision, targetRev);
        if (state.savedRevision >= state.revision) {
          state.clearWithoutHistory = false;
        }
        await refresh();
        return { ok: true, held: false };
      } catch (error) {
        reportError(translate('paint.session.saveMarksFailed'), error);
        return { ok: false, held: false, error };
      } finally {
        if (state.inFlight === write) {
          state.inFlight = undefined;
          state.inFlightRevision = undefined;
        }
      }
    })();
    state.inFlight = write;
    return await write;
  }

  async function persistKey(key: string): Promise<PaintFlushResult> {
    const state = paintStates.get(key);
    if (!state) return { ok: true, held: false };
    if (state.inFlight) {
      const waitedRev = state.inFlightRevision ?? state.revision;
      const outcome = await state.inFlight;
      if (paintStates.get(key) !== state) return { ok: true, held: false };
      if (!state.timer && isDirty(state) && (outcome.ok || state.revision > waitedRev)) {
        return persistKey(key);
      }
      return outcome;
    }
    if (!isDirty(state)) return { ok: true, held: false };
    const outcome = await sendCurrentRevision(key, state);
    if (!outcome.ok || paintStates.get(key) !== state) return outcome;
    if (!state.timer && isDirty(state)) {
      return persistKey(key);
    }
    return outcome;
  }

  async function flushKey(key: string): Promise<PaintFlushResult> {
    const state = paintStates.get(key);
    if (!state) return { ok: true, held: false };
    clearTimeout(state.timer);
    state.timer = undefined;
    while (true) {
      if (state.inFlight) {
        const outcome = await state.inFlight;
        if (!outcome.ok) return outcome;
        if (paintStates.get(key) !== state) return { ok: true, held: false };
        clearTimeout(state.timer);
        state.timer = undefined;
        // Another flush or background save may have started the next revision while we waited.
        continue;
      }
      if (!isDirty(state)) return { ok: true, held: false };
      const outcome = await sendCurrentRevision(key, state);
      if (!outcome.ok) return outcome;
      if (paintStates.get(key) !== state) return { ok: true, held: false };
      clearTimeout(state.timer);
      state.timer = undefined;
    }
  }

  async function savePaints(mediaIds?: readonly string[]): Promise<PaintFlushResult> {
    const filter = mediaIds ? new Set(mediaIds) : null;
    const matchingKeys = () =>
      [...paintStates.entries()]
        .filter(([, state]) => {
          if (filter && !filter.has(state.id)) return false;
          return state.timer !== undefined || state.inFlight !== undefined || isDirty(state);
        })
        .map(([key]) => key);

    let keys = matchingKeys();
    while (keys.length > 0) {
      const outcomes = await Promise.all(keys.map((key) => flushKey(key)));
      let ok = true;
      let held = false;
      let lastError: unknown;
      for (const outcome of outcomes) {
        if (!outcome.ok) {
          ok = false;
          if (outcome.held) held = true;
          if (outcome.error !== undefined) lastError = outcome.error;
        }
      }
      if (!ok) {
        return { ok: false, held, ...(lastError !== undefined ? { error: lastError } : {}) };
      }
      keys = matchingKeys();
    }
    return { ok: true, held: false };
  }

  async function endPainting(focusValue: boolean): Promise<void> {
    const target = get(paintTarget);
    if (!target) return;
    const ended = targetStep(target);
    paintTarget.set(null);
    paintingId = '';
    const saved = savePaints();
    if (ended === EDIT_MASK_STEP && read().editMasked) {
      flashEditMask();
    }
    if (focusValue) {
      await tick();
      const focusTarget =
        document.querySelector<HTMLElement>(`.composer-tool[data-paints="${ended}"]`) ??
        document.querySelector<HTMLElement>(`.fix-value[data-paints="${ended}"]`) ??
        document.querySelector<HTMLElement>(`.fix-row[data-step="${ended}"] .fix-value`);
      if (ended === EDIT_MASK_STEP) {
        suppressEditMaskFocus = true;
        focusTarget?.focus();
        suppressEditMaskFocus = false;
      } else {
        focusTarget?.focus();
      }
    }
    await saved;
  }

  function showCropGuide(fraction: number | null): void {
    cropGuide.set(fraction);
  }

  async function seeFixOnPhoto(fix: PatchStepId): Promise<void> {
    if (read().mainTab === 'compare') {
      onMainTab('preview');
      await tick();
    }
    onPage('preview');
    read().previewPane?.showPatchStep(fix);
    // Only a preview that opened remembers the row (a refused one leaves nothing behind).
    if (read().patchOn) onPatchOpener(fix);
  }

  return {
    noPaint,
    editMaskTarget,
    paintTarget: readonly(paintTarget),
    paintHistories: readonly(paintHistories),
    paintBrush: readonly(paintBrush),
    lastEditMaskMediaId: readonly(lastEditMaskMediaId),
    editMaskHover: readonly(editMaskHover),
    editMaskLinger: readonly(editMaskLinger),
    editMaskLingerTimer: readonly(editMaskLingerTimer),
    searches: readonly(searches),
    findSensitivity: readonly(findSensitivity),
    answeredSearches: readonly(answeredSearches),
    textLines: readonly(textLines),
    stampSearches: readonly(stampSearches),
    foundMask: readonly(foundMask),
    foundBoxes: readonly(foundBoxes),
    foundMaskKey: readonly(foundMaskKey),
    cropGuide: readonly(cropGuide),
    resetEditMask,
    showEditMask,
    removeFillBlocked,
    chooseRemoveMethod,
    previewRemoval,
    paintRepair,
    paintRemove,
    paintText,
    paintArea,
    clearArea,
    loadPaint,
    followPaintedPhoto,
    paintChanged,
    setPaintSize,
    ensureTextLines,
    setTextSensitivity,
    findMarksOpen,
    setFindSensitivity: findSensitivity.set,
    loadFoundMask,
    stopFind,
    clearFound,
    findStampsOpen,
    stopFindStamps,
    toggleStampRegion,
    clearFoundStamps,
    paintOverStamps,
    savePaints,
    endPainting,
    showCropGuide,
    seeFixOnPhoto,
  };
}
