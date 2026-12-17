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
  const paintSaves = new Map<string, ReturnType<typeof setTimeout>>();
  /** Every paint waiting to be sent, whichever target it belongs to. */
  const paintTargets = new Map<string, { target: PaintTarget; id: string }>();
  const heldSaves = new Set<string>();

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
    await savePaint({ kind: 'remove' }, photo.id);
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
    if (history) {
      paintHistories.update((histories) => ({ ...histories, [key]: commit(history, []) }));
      paintTargets.set(key, { target, id: photo.id });
      await savePaint(target, photo.id);
      return;
    }
    try {
      await api.setStepStrokes(photo.id, step, []);
      await refresh();
    } catch (error) {
      reportError(translate('paint.session.saveMarksFailed'), error);
    }
  }

  async function loadPaint(target: PaintTarget, id: string): Promise<void> {
    const key = paintKey(target, id);
    if (get(paintHistories)[key]) return;
    try {
      const strokes = await api.getStepStrokes(id, targetStep(target));
      const histories = get(paintHistories);
      if (!histories[key]) paintHistories.set({ ...histories, [key]: emptyHistory(strokes) });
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
    if (previousTarget && paintSaves.has(paintKey(previousTarget, previous))) {
      void savePaint(previousTarget, previous);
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
    clearTimeout(paintSaves.get(key));
    paintSaves.set(
      key,
      setTimeout(() => void savePaint(target, id), PAINT_SAVE_DELAY),
    );
    paintTargets.set(key, { target, id });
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
    const waiting = [...heldSaves].filter((key) => key.endsWith(`|${id}`));
    for (const key of waiting) {
      heldSaves.delete(key);
      const entry = paintTargets.get(key);
      if (entry) void savePaint(entry.target, entry.id);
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

  async function savePaint(target: PaintTarget, id: string): Promise<void> {
    const key = paintKey(target, id);
    // The host takes no paint while it looks for marks on this photo: the strokes wait for it.
    if (searchOf(get(searches), id).status === 'searching') {
      clearTimeout(paintSaves.get(key));
      paintSaves.delete(key);
      heldSaves.add(key);
      paintTargets.set(key, { target, id });
      return;
    }
    clearTimeout(paintSaves.get(key));
    paintSaves.delete(key);
    paintTargets.delete(key);
    const history = get(paintHistories)[key];
    // A photo taken out of the queue took its paint with it.
    if (!history || !read().snapshot.media.some((media) => media.id === id)) return;
    try {
      await api.setStepStrokes(id, targetStep(target), history.strokes);
      await refresh();
    } catch (error) {
      reportError(translate('paint.session.saveMarksFailed'), error);
    }
  }

  async function savePaints(): Promise<void> {
    await Promise.all(
      [...paintSaves.keys()].map((key) => {
        const waiting = paintTargets.get(key);
        return waiting ? savePaint(waiting.target, waiting.id) : undefined;
      }),
    );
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
