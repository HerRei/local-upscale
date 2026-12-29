<script lang="ts">
  import { backendDetail } from './lib/backendText';
  import Icon from './Icon.svelte';
  import MoreMenu, { type MoreMenuItem } from './MoreMenu.svelte';
  import Progress from './Progress.svelte';
  import { formatNumber, t } from './lib/i18n';
  import { tabFromKey } from './lib/keyboard';
  import {
    CHAINED_EDIT_FAILED,
    EMPTY_QUEUE_ROW,
    followAllowed,
    interruptedLabel,
    interruptedReason,
    isRetryableQueueFailure,
    keepSameRows,
    liveQueueRow,
    plainFailureReason,
    queueRowStates,
    waitingOrder,
    type QueueRowState,
  } from './lib/rowRun';
  import { onDestroy, tick, type Snippet } from 'svelte';
  import FileName from './FileName.svelte';
  import OutputsList from './OutputsList.svelte';
  import { type OutputGroup } from './lib/compareOutputs';
  import type { TrashErrorState } from './lib/trashOutputs';
  import type { ComparePick, ResultSummary } from './lib/types';
  import { formatClipLength } from './lib/format';
  import { systemPlatform } from './lib/platform';
  import { jobFailureSentence, probeErrorSentence } from './lib/plainError';
  import type { StepNameSettings } from './lib/jobSteps';
  import { needThumbnail } from './lib/needThumbnail';
  import type { JobRecord, JobStep, MediaItem } from './lib/types';

  interface Props {
    groups: OutputGroup[];
    thumbnailsActive?: boolean;
    requestThumbnail?: ((media: MediaItem) => void) | undefined;
    picks: ComparePick[];
    togglePick: (pick: ComparePick) => void;
    clearPicks: () => void;
    clearOutputs: () => void;
    trashResult?: ((mediaId: string, result: ResultSummary) => Promise<void> | void) | undefined;
    retryTrashResult?:
      ((mediaId: string, result: ResultSummary) => Promise<void> | void) | undefined;
    hideResult?: ((mediaId: string, result: ResultSummary) => Promise<void> | void) | undefined;
    trashAllOutputs?: (() => void) | undefined;
    trashBlockReason?: ((result: ResultSummary) => string) | undefined;
    trashError?: TrashErrorState | null;
    onShowTrashDetails?: ((error: TrashErrorState) => void) | undefined;
    revealOutput?: ((path: string) => Promise<void>) | undefined;
    trashingAllOutputs?: boolean;
    trashingJobIds?: ReadonlySet<string>;
    shown?: ComparePick | null;
    showResult: (pick: ComparePick) => void;
    openCompare: () => void;
    compareActive: boolean;
    comparePickNote?: string;
    historyError?: string;
    openerError?: { jobId?: string; path?: string; error: unknown } | null;
    items: MediaItem[];
    jobs: JobRecord[];
    activeJobId: string;
    /** Live progress and step list of the active job, passed without remapping `jobs`. */
    activeProgress?: number | undefined;
    patchRunningMediaId?: string;
    activeJobSteps?: readonly JobStep[];
    stepNameSettings?: StepNameSettings | undefined;
    showJobProgress?: boolean;
    showProgressNumbers?: boolean;
    savingJobIds?: ReadonlySet<string> | undefined;
    /** Section previews: their stop or failure does not mark the video's row. */
    previewJobIds?: ReadonlySet<string>;
    /** The jobs of the batch the engine was sent; they cannot be removed from under it. */
    engineJobIds?: string[];
    compactHidden?: boolean;
    scopeWarning: boolean;
    scopeHint: string;
    benchmarkRunning: boolean;
    inflightMediaIds: Set<string>;
    addFiles: (replace?: boolean) => Promise<void>;
    locked?: boolean;
    selectQueueMedia: (id: string) => Promise<void>;
    addFolder: () => Promise<void>;
    removeMedia: (id: string) => Promise<void>;
    removeQueued?: ((jobId: string, mediaId: string) => Promise<void>) | undefined;
    reorderQueue?: ((jobIds: string[]) => Promise<string[]>) | undefined;
    retryJob?: ((jobId: string) => Promise<void> | void) | undefined;
    /** Plan line for a row that keeps its own settings, shown in its `title` (W-25). */
    ownPlanLine?: ((media: MediaItem) => string) | undefined;
    clearMedia: () => void;
    /** When Start is enabled, moves keyboard focus directly to the primary Start button. */
    onSkipToStart?: (() => void) | undefined;
    skipToStartHref?: string;
    /** The start button for every listed file; it stands right under the list, and in
     *  the same place while the outputs are shown. */
    startAll?: Snippet | undefined;
    /** Rows that Upscale all leaves out, with the reason: the window's own size and model checks. */
    skipReasons?: ReadonlyMap<string, string>;
  }

  let {
    groups,
    thumbnailsActive = false,
    requestThumbnail = undefined,
    picks,
    togglePick,
    clearPicks,
    clearOutputs,
    trashResult = undefined,
    retryTrashResult = undefined,
    hideResult = undefined,
    trashAllOutputs = undefined,
    trashBlockReason = undefined,
    trashError = null,
    onShowTrashDetails = undefined,
    revealOutput = undefined,
    trashingAllOutputs = false,
    trashingJobIds = new Set<string>(),
    shown = null,
    showResult,
    openCompare,
    compareActive,
    comparePickNote = '',
    historyError = '',
    openerError = null,
    items,
    jobs,
    activeJobId,
    activeProgress = undefined,
    patchRunningMediaId = '',
    activeJobSteps = [],
    stepNameSettings = undefined,
    showJobProgress = true,
    showProgressNumbers = true,
    savingJobIds = undefined,
    previewJobIds = undefined,
    engineJobIds = [],
    compactHidden = false,
    scopeWarning,
    scopeHint,
    benchmarkRunning,
    inflightMediaIds,
    addFiles,
    locked = false,
    selectQueueMedia,
    addFolder,
    removeMedia,
    removeQueued = undefined,
    reorderQueue = undefined,
    retryJob = undefined,
    ownPlanLine = undefined,
    clearMedia,
    onSkipToStart = undefined,
    skipToStartHref = '#action-start',
    startAll = undefined,
    skipReasons = new Map<string, string>(),
  }: Props = $props();

  /** ` · 1.7 MP` in the reader's number format; none under 0.1 MP, where W × H says it all. */
  function megapixelPart(width: number, height: number): string {
    const mp = (width * height) / 1_000_000;
    if (mp < 0.05) return '';
    return ` · ${formatNumber(mp, { minimumFractionDigits: 1, maximumFractionDigits: 1 })} MP`;
  }

  let paneEl: HTMLElement | undefined = $state();

  let tab: 'inputs' | 'outputs' = $state('inputs');
  /** Inputs whose outputs the user hid, for the session. */
  let foldedOutputs = $state(new Set<string>());
  let outputCount = $derived(groups.reduce((n, group) => n + group.outputs.length, 0));
  function tabKey(event: KeyboardEvent): void {
    const next = tabFromKey(event.key, tab === 'inputs' ? 0 : 1, 2);
    if (next === null) return;
    event.preventDefault();
    tab = next === 0 ? 'inputs' : 'outputs';
    (event.currentTarget as HTMLElement)
      .querySelectorAll<HTMLButtonElement>('[role="tab"]')
      [next]?.focus();
  }

  // The window hands over new objects whenever any of its state changes (a progress tick ten
  // times a second). These keep what did not change, so a row redraws only when its own
  // picture, job or live state did.
  const jobList = $derived(jobs);
  const batchJobIds = $derived(engineJobIds);
  const engineIdSet = $derived(new Set(batchJobIds));
  const hasRunningQueue = $derived(
    Boolean(activeJobId) ||
      jobList.some((job) => ['queued', 'starting', 'running', 'cancelling'].includes(job.status)),
  );
  const waitingPlaces = $derived(waitingOrder(jobList));
  const waitingJobsOrdered = $derived(
    jobList
      .filter((job) => job.status === 'queued' && !engineIdSet.has(job.id))
      .sort((a, b) => (waitingPlaces.get(a.id)?.i ?? 0) - (waitingPlaces.get(b.id)?.i ?? 0)),
  );
  const thumbsActive = $derived(thumbnailsActive);
  const thumbRequest = $derived(requestThumbnail);
  let keptInflight: Set<string> | undefined;
  const inflight = $derived.by(() => {
    const next = inflightMediaIds;
    if (
      keptInflight &&
      keptInflight.size === next.size &&
      [...next].every((id) => keptInflight!.has(id))
    )
      return keptInflight;
    keptInflight = next;
    return next;
  });
  let keptRows: Map<string, QueueRowState> | undefined;
  /** Every row without the active job's live state, each kept while it reads the same. */
  const rows = $derived.by(() => {
    keptRows = keepSameRows(
      keptRows,
      queueRowStates(
        jobList,
        activeJobId,
        batchJobIds,
        savingJobIds ? { savingJobIds } : undefined,
        $t,
        previewJobIds,
      ),
    );
    return keptRows;
  });
  const movableWaitingByMedia = $derived.by(() => {
    const map = new Map<string, JobRecord[]>();
    for (const job of waitingJobsOrdered) {
      const state = rows.get(job.media_id);
      if (state?.run.kind !== 'queued' || state.worked) continue;
      const existing = map.get(job.media_id);
      if (existing) existing.push(job);
      else map.set(job.media_id, [job]);
    }
    return map;
  });
  const isWaitingRow = (mediaId: string): boolean =>
    (movableWaitingByMedia.get(mediaId)?.length ?? 0) > 0;
  /** Media list with waiting rows ordered to follow the host's waiting queue order (W-23). */
  const list = $derived.by(() => {
    const waitingSlots: number[] = [];
    for (let index = 0; index < items.length; index += 1) {
      if (isWaitingRow(items[index].id)) waitingSlots.push(index);
    }
    if (waitingSlots.length < 2) return items;
    const rank = (mediaId: string): number => {
      const firstJob = movableWaitingByMedia.get(mediaId)?.[0];
      return firstJob
        ? (waitingPlaces.get(firstJob.id)?.i ?? Number.MAX_SAFE_INTEGER)
        : Number.MAX_SAFE_INTEGER;
    };
    const sorted = [...waitingSlots]
      .map((slot) => ({ item: items[slot], slot, order: rank(items[slot].id) }))
      .sort((a, b) => a.order - b.order || a.slot - b.slot);
    if (sorted.every((entry, idx) => entry.slot === waitingSlots[idx])) return items;
    const next = [...items];
    for (let idx = 0; idx < waitingSlots.length; idx += 1) {
      next[waitingSlots[idx]] = sorted[idx].item;
    }
    return next;
  });
  const waitingMediaOrder = $derived.by(() => {
    const seen = new Set<string>();
    const ordered: string[] = [];
    for (const job of waitingJobsOrdered) {
      if (seen.has(job.media_id) || !isWaitingRow(job.media_id)) continue;
      seen.add(job.media_id);
      ordered.push(job.media_id);
    }
    return ordered;
  });
  let draggingMediaId = $state('');
  let dropTarget = $state<{ mediaId: string; edge: 'before' | 'after' } | null>(null);
  let reorderStatus = $state('');

  function moveMediaInWaitingOrder(
    sourceMediaId: string,
    targetMediaId: string,
    edge: 'before' | 'after',
  ): string[] | null {
    const allIds = waitingJobsOrdered.map((job) => job.id);
    const movingIds = (movableWaitingByMedia.get(sourceMediaId) ?? []).map((job) => job.id);
    if (!movingIds.length) return null;
    const movingSet = new Set(movingIds);
    const remaining = allIds.filter((id) => !movingSet.has(id));
    const targetIds = (movableWaitingByMedia.get(targetMediaId) ?? [])
      .map((job) => job.id)
      .filter((id) => !movingSet.has(id));
    if (!targetIds.length) return null;
    const insertAt =
      edge === 'before'
        ? remaining.indexOf(targetIds[0])
        : remaining.indexOf(targetIds[targetIds.length - 1]) + 1;
    if (insertAt < 0) return null;
    const nextIds = [...remaining.slice(0, insertAt), ...movingIds, ...remaining.slice(insertAt)];
    if (nextIds.length === allIds.length && nextIds.every((id, idx) => id === allIds[idx])) {
      return null;
    }
    return nextIds;
  }

  async function commitReorder(
    mediaId: string,
    nextJobIds: string[],
    focusSelector?: string,
  ): Promise<void> {
    const media = items.find((item) => item.id === mediaId);
    const ownIds = new Set((movableWaitingByMedia.get(mediaId) ?? []).map((job) => job.id));
    const resolved = reorderQueue ? await reorderQueue(nextJobIds) : nextJobIds;
    const order = resolved?.length ? resolved : nextJobIds;
    const pos = order.findIndex((id) => ownIds.has(id));
    if (media && pos >= 0) {
      reorderStatus = $t('queue.row.reorderStatus', {
        name: media.name,
        position: formatNumber(pos + 1, { useGrouping: false }),
        total: formatNumber(order.length, { useGrouping: false }),
      });
    }
    if (focusSelector) {
      focusedId = mediaId;
      await tick();
      listEl
        ?.querySelector<HTMLButtonElement>(
          `.media-row[data-media-id="${CSS.escape(mediaId)}"] ${focusSelector}`,
        )
        ?.focus();
    }
  }

  function stopDragListeners(): void {
    if (typeof window === 'undefined') return;
    window.removeEventListener('pointermove', onDragMove);
    window.removeEventListener('pointerup', onDragEnd);
    window.removeEventListener('pointercancel', onDragCancel);
  }

  function onDragMove(event: PointerEvent): void {
    if (!draggingMediaId) return;
    const waitingEls = drawnRows().filter((el) => isWaitingRow(el.dataset.mediaId ?? ''));
    if (!waitingEls.length) {
      dropTarget = null;
      return;
    }
    let chosen: { mediaId: string; edge: 'before' | 'after' } | null = null;
    const firstRect = waitingEls[0].getBoundingClientRect();
    const lastRect = waitingEls[waitingEls.length - 1].getBoundingClientRect();
    if (event.clientY <= firstRect.top) {
      chosen = { mediaId: waitingEls[0].dataset.mediaId ?? '', edge: 'before' };
    } else if (event.clientY >= lastRect.bottom) {
      chosen = {
        mediaId: waitingEls[waitingEls.length - 1].dataset.mediaId ?? '',
        edge: 'after',
      };
    } else {
      let bestDist = Infinity;
      for (const el of waitingEls) {
        const rect = el.getBoundingClientRect();
        const mid = rect.top + rect.height / 2;
        const dist = Math.abs(event.clientY - mid);
        if (dist < bestDist) {
          bestDist = dist;
          chosen = {
            mediaId: el.dataset.mediaId ?? '',
            edge: event.clientY < mid ? 'before' : 'after',
          };
        }
      }
    }
    dropTarget = chosen && chosen.mediaId ? chosen : null;
  }

  function onDragEnd(): void {
    stopDragListeners();
    const source = draggingMediaId;
    const target = dropTarget;
    draggingMediaId = '';
    dropTarget = null;
    if (!source || !target) return;
    const nextIds = moveMediaInWaitingOrder(source, target.mediaId, target.edge);
    if (nextIds) void commitReorder(source, nextIds);
  }

  function onDragCancel(): void {
    stopDragListeners();
    draggingMediaId = '';
    dropTarget = null;
  }

  function startDrag(event: PointerEvent, mediaId: string): void {
    if (event.button !== 0 || !isWaitingRow(mediaId)) return;
    event.preventDefault();
    event.stopPropagation();
    listUsed();
    draggingMediaId = mediaId;
    dropTarget = null;
    window.addEventListener('pointermove', onDragMove);
    window.addEventListener('pointerup', onDragEnd);
    window.addEventListener('pointercancel', onDragCancel);
  }

  onDestroy(() => stopDragListeners());
  const activeMediaId = $derived(
    activeJobId ? (jobList.find((job) => job.id === activeJobId)?.media_id ?? '') : '',
  );
  /** The active job's row with its live progress and step: the one row a tick changes. */
  const liveRow = $derived(
    liveQueueRow(
      jobList,
      rows,
      activeJobId,
      {
        progress: activeProgress,
        steps: activeJobSteps,
        stepNameSettings,
        showProgressNumbers,
        savingJobIds,
      },
      $t,
    )?.state,
  );
  const rowState = (id: string): QueueRowState =>
    (id === activeMediaId ? liveRow : undefined) ?? rows.get(id) ?? EMPTY_QUEUE_ROW;

  /** The row that held the keyboard goes with the item; the focus moves to the row that takes its place. */
  async function removeRow(id: string, worked = false): Promise<void> {
    const index = list.findIndex((item) => item.id === id);
    await removeMedia(id);
    if (worked) return;
    await tick();
    if (document.activeElement && document.activeElement !== document.body) return;
    const buttons = document.querySelectorAll<HTMLButtonElement>(
      '.media-list .remove:enabled:not([aria-disabled="true"])',
    );
    // The buttons are those of the rows drawn: the first at or after the one removed.
    const position = drawnIndexes.findIndex((drawnIndex) => drawnIndex >= index);
    buttons[position < 0 ? buttons.length - 1 : Math.min(position, buttons.length - 1)]?.focus();
  }

  /** When the user last scrolled or used the list; the list follows the work only after 10 s of calm. */
  let listUsedAt = -Infinity;
  const listUsed = () => (listUsedAt = Date.now());
  let listEl: HTMLElement | undefined = $state();
  // Wheel and touch only note that the list was used; they must not hold up scrolling.
  $effect(() => {
    const element = listEl;
    if (!element) return;
    element.addEventListener('wheel', listUsed, { passive: true });
    element.addEventListener('touchstart', listUsed, { passive: true });
    return () => {
      element.removeEventListener('wheel', listUsed);
      element.removeEventListener('touchstart', listUsed);
    };
  });
  let runningIds = new Set<string>();
  const runningKey = $derived(
    list
      .filter((media) => rowState(media.id).run.kind === 'running')
      .map((media) => media.id)
      .join('\u0000'),
  );
  $effect(() => {
    void followWork(new Set(runningKey ? runningKey.split('\u0000') : []));
  });

  // A long list draws the rows in and near the visible part and a few others (`drawnIndexes`);
  // empty blocks of the height of the rows not drawn keep the scroll bar and every position as
  // if all were drawn (blocks, not the list's padding: WebKit leaves a scrolling box's bottom
  // padding out of what it scrolls). A short list draws every row and no block.
  /** How far beyond the visible part rows are drawn, so Tab and quick scrolling find them. */
  const DRAWN_BEYOND_PX = 1600;
  let scrollTop = $state(0);
  let viewHeight = $state(0);
  /** Heights of rows that were drawn, by media id; others count as `rowHeight`. */
  const heights = new Map<string, number>();
  let rowHeight = 64;
  let heightsVersion = 0;
  let heightsChanged = $state(0);
  let focusedId = $state('');
  const offsets = $derived.by(() => {
    void heightsChanged;
    const tops = new Float64Array(list.length + 1);
    for (let index = 0; index < list.length; index += 1) {
      tops[index + 1] = tops[index] + (heights.get(list[index].id) ?? rowHeight);
    }
    return tops;
  });
  /** The first index whose row ends below `y`. */
  function rowAt(y: number): number {
    let low = 0;
    let high = list.length;
    while (low < high) {
      const middle = (low + high) >> 1;
      if (offsets[middle + 1] <= y) low = middle + 1;
      else high = middle;
    }
    return low;
  }
  const focusedIndex = $derived(focusedId ? list.findIndex((media) => media.id === focusedId) : -1);
  /** The one row index in the Tab order: the focused row, else the selected row, else the first. */
  const activeRowIndex = $derived.by(() => {
    if (focusedIndex >= 0) return focusedIndex;
    const selected = list.findIndex((media) => media.selected);
    return selected >= 0 ? selected : 0;
  });
  /** The list's height; before it has one, the window's stands in for it. */
  const shownHeight = $derived(
    viewHeight || (typeof window === 'undefined' ? 0 : window.innerHeight),
  );
  /** Where the list shows from: a list that got shorter ends higher up, also before the
   *  browser has moved its scroll position. */
  const shownTop = $derived(
    Math.min(scrollTop, Math.max(0, (offsets[list.length] ?? 0) - shownHeight)),
  );
  /** The indexes drawn, in order: the rows in and near the visible part; wherever it is, the
   *  row that holds the keyboard with the rows next to it, which Tab and Shift+Tab reach; and
   *  the first and last rows, where Tab from above and Shift+Tab from below the list land. */
  const drawnIndexes = $derived.by(() => {
    const first = rowAt(shownTop - DRAWN_BEYOND_PX);
    const last = Math.min(list.length, rowAt(shownTop + shownHeight + DRAWN_BEYOND_PX) + 1);
    const wanted = new Set([0, list.length - 1, activeRowIndex]);
    if (focusedIndex >= 0) {
      for (const index of [focusedIndex - 1, focusedIndex, focusedIndex + 1]) wanted.add(index);
    }
    const apart = [...wanted]
      .filter((index) => index >= 0 && index < list.length && (index < first || index >= last))
      .sort((a, b) => a - b);
    const indexes = apart.filter((index) => index < first);
    for (let index = first; index < last; index += 1) indexes.push(index);
    indexes.push(...apart.filter((index) => index >= last));
    return indexes;
  });
  const drawn = $derived(drawnIndexes.map((index) => list[index]));
  /** The row elements drawn, in the order of `drawn`. */
  const drawnRows = (): HTMLElement[] =>
    listEl ? [...listEl.querySelectorAll<HTMLElement>(':scope > .media-row')] : [];
  /** The height of the rows not drawn just above the drawn row at `position`. */
  function gapBefore(position: number): number {
    const above = position > 0 ? offsets[drawnIndexes[position - 1] + 1] : 0;
    return (offsets[drawnIndexes[position]] ?? 0) - above;
  }
  const padBottom = $derived(
    drawnIndexes.length
      ? (offsets[list.length] ?? 0) - (offsets[drawnIndexes[drawnIndexes.length - 1] + 1] ?? 0)
      : 0,
  );

  $effect(() => {
    const element = listEl;
    if (!element) return;
    const scrolled = () => (scrollTop = element.scrollTop);
    const resized = () => (viewHeight = element.clientHeight);
    resized();
    scrolled();
    element.addEventListener('scroll', scrolled, { passive: true });
    const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(resized);
    observer?.observe(element);
    return () => {
      element.removeEventListener('scroll', scrolled);
      observer?.disconnect();
    };
  });
  /** Learns the exact heights of the rows drawn (a row at 110 % is 70.4 px; `offsetHeight`
   *  would round it); a change moves the rows below. When every row drawn changed, as with a
   *  new interface scale, the rows not drawn are taken to have changed with them. */
  function measureRows(): void {
    const rows = drawn;
    const children = drawnRows();
    const measured: [string, number][] = [];
    for (let index = 0; index < rows.length && index < children.length; index += 1) {
      const height = children[index].getBoundingClientRect().height;
      if (height) measured.push([rows[index].id, height]);
    }
    if (!measured.length) return;
    const known = measured.filter(([id]) => heights.has(id));
    if (
      !heights.size ||
      (known.length > 1 && known.every(([id, height]) => heights.get(id) !== height))
    ) {
      heights.clear();
      rowHeight = measured[0][1];
    }
    let changed = false;
    for (const [id, height] of measured) {
      if (heights.get(id) === height) continue;
      heights.set(id, height);
      changed = true;
    }
    // Written without being read, so the effect below does not wait on its own change.
    if (changed) heightsChanged = ++heightsVersion;
  }
  let rowObserver: ResizeObserver | undefined;
  $effect(() => {
    if (!listEl || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(measureRows);
    rowObserver = observer;
    return () => {
      observer.disconnect();
      if (rowObserver === observer) rowObserver = undefined;
    };
  });
  // Measure the rows drawn, and again whenever one of them changes size without being drawn
  // again (a new interface scale, a line that wraps).
  $effect(() => {
    const element = listEl;
    void drawn;
    if (!element) return;
    measureRows();
    const observer = rowObserver;
    const children = drawnRows();
    for (const child of children) observer?.observe(child);
    return () => {
      for (const child of children) observer?.unobserve(child);
    };
  });

  /** Scrolls the list so the row at `index` is in view, as `scrollIntoView` with `nearest`. */
  async function revealRow(index: number): Promise<void> {
    if (index < 0 || !listEl) return;
    if (!drawnIndexes.includes(index)) {
      const top = offsets[index];
      const bottom = offsets[index + 1];
      if (top < listEl.scrollTop) listEl.scrollTop = top;
      else if (bottom > listEl.scrollTop + listEl.clientHeight)
        listEl.scrollTop = bottom - listEl.clientHeight;
      scrollTop = listEl.scrollTop;
      await tick();
    }
    drawnRows()[drawnIndexes.indexOf(index)]?.scrollIntoView?.({
      block: 'nearest',
    });
  }

  /** Shows the Inputs tab with this input in view: a result that was just added as one. */
  export async function showInput(id: string): Promise<void> {
    tab = 'inputs';
    await tick();
    await revealRow(list.findIndex((media) => media.id === id));
  }

  /** Switches the Media pane to the Outputs tab (e.g. from Compare's empty state). */
  export function showOutputs(): void {
    tab = 'outputs';
  }

  /** Moves keyboard focus to the selected Media row (or active Outputs row / tab fallback). */
  export async function focusSelectedRow(): Promise<boolean> {
    if (tab === 'inputs' && list.length) {
      const selectedIdx = list.findIndex((media) => media.selected);
      const targetIdx = selectedIdx >= 0 ? selectedIdx : activeRowIndex;
      const targetMedia = list[targetIdx];
      if (targetMedia) {
        focusedId = targetMedia.id;
        await revealRow(targetIdx);
        await tick();
        const button = listEl?.querySelector<HTMLButtonElement>(
          `.media-row[data-media-id="${CSS.escape(targetMedia.id)}"] .media-select`,
        );
        if (button) {
          button.focus();
          return true;
        }
      }
    }
    if (tab === 'outputs') {
      const outputButton = paneEl?.querySelector<HTMLButtonElement>(
        '.outputs-list .media-select[tabindex="0"], .outputs-list .media-select',
      );
      if (outputButton) {
        outputButton.focus();
        return true;
      }
    }
    const activeTab = paneEl?.querySelector<HTMLButtonElement>(
      '[role="tablist"] [role="tab"][aria-selected="true"]',
    );
    if (activeTab) {
      activeTab.focus();
      return true;
    }
    return false;
  }

  /** A picture that starts running scrolls into view; focus and selection stay where they are. */
  async function followWork(now: Set<string>): Promise<void> {
    const started = [...now].filter((id) => !runningIds.has(id));
    runningIds = now;
    if (!started.length || !followAllowed(listUsedAt, Date.now())) return;
    await tick();
    await revealRow(list.findIndex((media) => media.id === started[0]));
  }

  /** The row that holds the focus stays drawn, with the rows next to it, wherever the list
   *  is scrolled: the focus stays where it was, as with every row drawn. */
  function focusMoved(event: FocusEvent): void {
    // Focus moving inside the list fires focusout before focusin. Letting go of the row in
    // between could undraw the very row that takes the focus next, and the focus would be lost.
    if (event.type === 'focusout' && listEl?.contains(event.relatedTarget as Node | null)) return;
    const target = event.target as HTMLElement;
    const row = target.closest?.('.media-row');
    const index = row ? drawnRows().indexOf(row as HTMLElement) : -1;
    focusedId = event.type === 'focusin' && index >= 0 ? (drawn[index]?.id ?? '') : '';
  }
  async function listKeydown(event: KeyboardEvent): Promise<void> {
    listUsed();
    if (!list.length) return;
    const target = event.target as HTMLElement | null;
    const rowEl = target?.closest?.('.media-row') as HTMLElement | null;
    if (!rowEl) return;
    const mediaId = rowEl.dataset.mediaId ?? '';
    const current = list.findIndex((media) => media.id === mediaId);
    if (current < 0) return;

    if (event.altKey && (event.key === 'ArrowUp' || event.key === 'ArrowDown')) {
      const waitingIndex = waitingMediaOrder.indexOf(mediaId);
      if (waitingIndex < 0) return;
      event.preventDefault();
      const delta = event.key === 'ArrowUp' ? -1 : 1;
      const targetIndex = waitingIndex + delta;
      if (targetIndex < 0 || targetIndex >= waitingMediaOrder.length) return;
      const nextJobIds = moveMediaInWaitingOrder(
        mediaId,
        waitingMediaOrder[targetIndex],
        delta < 0 ? 'before' : 'after',
      );
      if (nextJobIds) {
        const focusSelector = target?.closest('.drag-grip') ? '.drag-grip' : '.media-select';
        void commitReorder(mediaId, nextJobIds, focusSelector);
      }
      return;
    }

    if (event.key === 'ArrowRight' && target?.closest('.media-select')) {
      const nextBtn =
        rowEl.querySelector<HTMLButtonElement>('.row-retry') ??
        rowEl.querySelector<HTMLButtonElement>('.remove');
      if (nextBtn) {
        event.preventDefault();
        nextBtn.focus();
      }
      return;
    }
    if (event.key === 'ArrowRight' && target?.closest('.row-retry')) {
      const removeBtn = rowEl.querySelector<HTMLButtonElement>('.remove');
      if (removeBtn) {
        event.preventDefault();
        removeBtn.focus();
      }
      return;
    }
    if (event.key === 'ArrowLeft' && target?.closest('.remove')) {
      const prevBtn =
        rowEl.querySelector<HTMLButtonElement>('.row-retry') ??
        rowEl.querySelector<HTMLButtonElement>('.media-select');
      if (prevBtn) {
        event.preventDefault();
        prevBtn.focus();
      }
      return;
    }
    if (event.key === 'ArrowLeft' && target?.closest('.row-retry')) {
      const selectBtn = rowEl.querySelector<HTMLButtonElement>('.media-select');
      if (selectBtn) {
        event.preventDefault();
        selectBtn.focus();
      }
      return;
    }

    let next = -1;
    if (event.key === 'ArrowDown') next = Math.min(list.length - 1, current + 1);
    else if (event.key === 'ArrowUp') next = Math.max(0, current - 1);
    else if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = list.length - 1;
    if (next < 0) return;

    event.preventDefault();
    const targetMedia = list[next];
    if (!targetMedia) return;
    focusedId = targetMedia.id;
    await revealRow(next);
    await tick();
    listEl
      ?.querySelector<HTMLButtonElement>(
        `.media-row[data-media-id="${CSS.escape(targetMedia.id)}"] .media-select`,
      )
      ?.focus();
    if (next !== current || !targetMedia.selected) {
      void selectQueueMedia(targetMedia.id);
    }
  }

  const mediaMoreItems = $derived<MoreMenuItem[]>([
    {
      id: 'clear',
      label: $t('shell.media.clear'),
      disabled: Boolean(activeJobId),
      title: activeJobId ? $t('shell.media.clearDisabledTitle') : undefined,
      onSelect: clearMedia,
    },
  ]);
</script>

<aside
  bind:this={paneEl}
  class="media-pane pane"
  role="region"
  aria-label={$t('shell.media.paneAria')}
  class:compact-hidden={compactHidden}
>
  <!-- The tabs are the pane's heading; each shows how many items it holds. -->
  <div class="pane-heading" data-tauri-drag-region>
    <div
      class="view-switch pane-tabs"
      role="tablist"
      tabindex="-1"
      aria-label={$t('shell.media.paneAria')}
      onkeydown={tabKey}
    >
      <button
        role="tab"
        aria-selected={tab === 'inputs'}
        tabindex={tab === 'inputs' ? 0 : -1}
        class:active={tab === 'inputs'}
        onclick={() => (tab = 'inputs')}
      >
        {$t('shell.media.inputsTab')}{#if list.length}{' '}<span class="tab-count">
            {list.length}
          </span>{/if}
      </button>
      <button
        role="tab"
        aria-selected={tab === 'outputs'}
        tabindex={tab === 'outputs' ? 0 : -1}
        class:active={tab === 'outputs'}
        onclick={() => (tab = 'outputs')}
      >
        {$t('shell.media.outputsTab')}{#if outputCount}{' '}<span class="tab-count">
            {outputCount}
          </span>{/if}
      </button>
    </div>
  </div>

  {#if tab === 'outputs'}
    <OutputsList
      {groups}
      {thumbnailsActive}
      {requestThumbnail}
      {picks}
      {togglePick}
      {clearPicks}
      {clearOutputs}
      {trashResult}
      {retryTrashResult}
      {hideResult}
      {trashAllOutputs}
      {trashBlockReason}
      {trashError}
      {onShowTrashDetails}
      revealTrashFolder={revealOutput}
      queueRunning={Boolean(activeJobId)}
      trashingAll={trashingAllOutputs}
      {trashingJobIds}
      {shown}
      {showResult}
      {openCompare}
      {compareActive}
      pickNote={comparePickNote}
      error={historyError}
      {openerError}
      bind:folded={foldedOutputs}
    />
  {:else if list.length === 0}
    <p class="media-empty">{$t('shell.media.empty')}</p>
  {:else}
    {#if list.length === 1 && scopeWarning}
      <p class="mode-scope warning">{scopeHint}</p>
    {/if}
    <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
    <div
      class="media-list"
      role="list"
      bind:this={listEl}
      onpointerdown={listUsed}
      onkeydown={listKeydown}
      onfocusin={focusMoved}
      onfocusout={focusMoved}
    >
      {#each drawn as media, index (media.id)}
        {@const state = rowState(media.id)}
        {@const run = state.run}
        {@const waitingRow = isWaitingRow(media.id)}
        {@const waitingJobId = waitingRow
          ? movableWaitingByMedia.get(media.id)?.[0]?.id
          : undefined}
        {@const removeBlocked = state.worked || (inflight.has(media.id) && !waitingJobId)}
        {@const gap = gapBefore(index)}
        {@const isStop = drawnIndexes[index] === activeRowIndex}
        {@const probeError = media.probe_status === 'failed' ? probeErrorSentence(media) : ''}
        {@const ownTitle = media.own_settings && ownPlanLine ? ownPlanLine(media) : ''}
        {#if gap}<div class="media-gap" aria-hidden="true" style:height="{gap}px"></div>{/if}
        <div
          class="media-row"
          role="listitem"
          data-media-id={media.id}
          title={ownTitle || undefined}
          aria-setsize={list.length}
          aria-posinset={drawnIndexes[index] + 1}
          class:selected={media.selected}
          class:running={run.kind === 'running'}
          class:several={run.lines.length > 1 ||
            Boolean(!inflight.has(media.id) && state.failed && state.chainedFailed)}
          class:dragging={draggingMediaId === media.id}
          class:drop-before={dropTarget?.mediaId === media.id && dropTarget.edge === 'before'}
          class:drop-after={dropTarget?.mediaId === media.id && dropTarget.edge === 'after'}
        >
          {#if waitingRow}<button
              type="button"
              class="drag-grip"
              tabindex="-1"
              aria-label={$t('queue.row.moveAria', { name: media.name })}
              title={$t(
                systemPlatform() === 'macos' ? 'queue.row.dragTitleMac' : 'queue.row.dragTitle',
              )}
              onpointerdown={(event) => startDrag(event, media.id)}
            >
              <Icon name="grip" size={12} />
            </button>{/if}<button
            class="media-select"
            type="button"
            tabindex={isStop ? 0 : -1}
            aria-current={media.selected ? 'true' : undefined}
            onclick={() => selectQueueMedia(media.id)}
          >
            <div
              class="thumb"
              use:needThumbnail={{
                media,
                active: thumbsActive,
                request: thumbRequest,
              }}
            >
              {#if media.preview_data_url}<img
                  src={media.preview_data_url}
                  alt=""
                  decoding="async"
                  width="44"
                  height="44"
                  onerror={() => thumbRequest?.(media)}
                />{:else}<Icon name={media.kind === 'video' ? 'video' : 'image'} size={16} />{/if}
              {#if media.kind === 'video'}<b><Icon name="play" size={12} /></b>{/if}
            </div>
            <div class="media-copy">
              <strong class:has-own-settings={Boolean(media.own_settings)}>
                {#if media.own_settings}<span
                    class="pick-mark own-settings-mark"
                    role="img"
                    aria-label={$t('queue.row.hasOwnSettings')}
                    title={$t('queue.row.hasOwnSettings')}
                  ></span>{/if}<FileName name={media.name} />
              </strong>
              {#if media.probe_status === 'failed'}<span
                  class="queue-state failed probe-error row-badge"
                  title={probeError || plainFailureReason(media.error) || undefined}
                >
                  <Icon name="alert" size={12} />{$t('queue.row.cantOpen')}
                </span>{:else}<span>
                  {media.probe_status === 'pending'
                    ? $t('viewer.activity.preparingPreview')
                    : media.width
                      ? `${media.width} × ${media.height}${media.kind === 'video' ? ` · ${formatClipLength(media.duration_seconds)}` : megapixelPart(media.width, media.height)}`
                      : $t('viewer.activity.preparingPreview')}
                </span>{/if}
              {#if media.hdr_format}<small class="queue-state">{media.hdr_format} HDR</small>{/if}
              {#if !inflight.has(media.id) && state.failed}<small
                  class="queue-state failed row-badge"
                  title={jobFailureSentence(state.failed.error_code, { name: media.name }) ||
                    plainFailureReason(state.failed.error) ||
                    undefined}
                >
                  <Icon name="alert" size={12} />{state.failed.chained_from &&
                  state.failed.error === CHAINED_EDIT_FAILED
                    ? $t('queue.row.chainedEditFailed')
                    : $t('modelLibrary.status.failed')}
                </small>{#if state.chainedFailed}<small
                    class="queue-state failed row-badge"
                    title={plainFailureReason(state.chainedFailed.error) ||
                      $t('queue.row.chainedEditFailed')}
                  >
                    <Icon name="alert" size={12} />{state.chainedFailed.error ===
                    CHAINED_EDIT_FAILED
                      ? $t('queue.row.chainedEditFailed')
                      : $t('modelLibrary.status.failed')}
                  </small>{/if}{:else if !inflight.has(media.id) && state.interrupted}<small
                  class="queue-state"
                  title={interruptedReason(state.interrupted.error, $t)}
                >
                  {interruptedLabel(state.interrupted.error, $t)}
                </small>{:else if !inflight.has(media.id) && state.cancelled}<small
                  class="queue-state"
                  title={backendDetail(state.cancelled.error, $t)}
                >
                  {$t('queue.row.cancelled')}
                </small>{:else if !inflight.has(media.id) && media.skip_reason}<small
                  class="queue-state skipped"
                  title={backendDetail(media.skip_reason, $t)}
                >
                  {$t('performance.v3.skipped')}
                </small>{:else if !inflight.has(media.id) && skipReasons.has(media.id)}<small
                  class="queue-state skipped"
                  title={skipReasons.get(media.id)}
                >
                  {$t('performance.v3.skipped')}
                </small>{/if}
              {#if run.lines.length}{#each run.lines as line, index (index)}<small
                    class="queue-state"
                    class:waiting={line.waiting ??
                      (line.text.startsWith('Waiting') || line.text.startsWith('and '))}
                    title={line.title || undefined}
                  >
                    {line.text}
                  </small>{/each}{:else if run.text}<small
                  class="queue-state"
                  title={run.title || undefined}
                >
                  {run.text}
                </small>{:else if hasRunningQueue && run.kind === 'idle' && !state.failed && !state.interrupted && !state.cancelled && !media.skip_reason && media.probe_status !== 'failed' && !media.error}<small
                  class="queue-state unqueued"
                >
                  {$t('queue.row.notInQueue')}
                </small>{/if}
            </div>
          </button>
          {#if !inflight.has(media.id) && state.failed && retryJob && !benchmarkRunning && isRetryableQueueFailure(state.failed)}<button
              type="button"
              class="link-button row-retry"
              tabindex="-1"
              title={$t('queue.row.tryAgainTitle', { name: media.name })}
              onclick={(event) => {
                event.stopPropagation();
                if (state.failed) void retryJob(state.failed.id);
              }}
            >
              {$t('common.tryAgain')}
            </button>{/if}
          <button
            type="button"
            class="remove"
            class:queued-remove={Boolean(waitingJobId)}
            tabindex="-1"
            aria-disabled={removeBlocked ? 'true' : undefined}
            title={removeBlocked
              ? $t('queue.row.cannotRemoveRunning')
              : waitingJobId
                ? $t('queue.row.takeOutOfQueue')
                : undefined}
            aria-label={$t('queue.row.removeAria', { name: media.name })}
            {...removeBlocked ? { 'aria-description': $t('queue.row.cannotRemoveRunning') } : {}}
            onclick={(event) => {
              event.stopPropagation();
              if (waitingJobId && removeQueued) {
                void removeQueued(waitingJobId, media.id);
              } else {
                void removeRow(media.id, removeBlocked);
              }
            }}
          >
            <svg
              xmlns="http://www.w3.org/2000/svg"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.5"
              stroke-linecap="round"
              stroke-linejoin="round"
            >
              <path d="M18 6 6 18" /><path d="m6 6 12 12" />
            </svg>
          </button>
          {#if run.kind === 'running' && (media.id !== activeMediaId || showJobProgress)}
            <!-- Only running rows carry a progress bar, so a long list stays quiet for screen readers. -->
            <Progress
              class="row-progress"
              edge="bottom"
              label={$t('queue.row.progressAria', { name: media.name })}
              value={run.progress === null ? null : run.progress / 100}
            />
          {:else if patchRunningMediaId === media.id}
            <Progress
              class="row-progress"
              edge="bottom"
              label={$t('queue.row.progressAria', { name: media.name })}
            />
          {/if}
        </div>
      {/each}
      {#if padBottom}<div
          class="media-gap"
          aria-hidden="true"
          style:height="{padBottom}px"
        ></div>{/if}
    </div>
    {#if onSkipToStart}
      <a
        href={skipToStartHref}
        class="skip-to-start"
        onclick={(event) => {
          event.preventDefault();
          onSkipToStart();
        }}
      >
        {$t('shell.media.skipToStart')}
      </a>
    {/if}
  {/if}

  {#if list.length && startAll}<div class="media-start">{@render startAll()}</div>{/if}
  {#if list.length && tab === 'inputs'}
    <div class="media-actions">
      <button
        type="button"
        class="button"
        disabled={benchmarkRunning}
        onclick={() => addFiles(false)}
      >
        {$t('shell.media.addFiles')}
      </button>
      <button
        type="button"
        class="button"
        title={$t('shell.media.addFolderTitle')}
        disabled={benchmarkRunning}
        onclick={addFolder}
      >
        {$t('shell.media.addFolder')}
      </button>
      <MoreMenu label={$t('shell.media.moreActionsAria')} items={mediaMoreItems} />
    </div>
  {/if}{#if reorderStatus}<span class="visually-hidden" role="status" aria-live="polite">
      {reorderStatus}
    </span>{/if}
</aside>

<style>
  /* The tab words carry 8 px of padding, so the row starts 8 px earlier to put their text
     where the pane's title used to be. */
  .pane-heading {
    padding-left: var(--space-4);
  }
  .tab-count {
    color: var(--secondary);
    font-size: var(--text-md);
    font-weight: 400;
  }
  .media-empty {
    margin: 0;
    padding: var(--space-6) var(--space-6);
    color: var(--tertiary);
    font-size: var(--text-md);
  }
</style>
