<script lang="ts">
  import Icon from './Icon.svelte';
  import MoreMenu, { type MoreMenuItem } from './MoreMenu.svelte';
  import Progress from './Progress.svelte';
  import { tabFromKey } from './lib/keyboard';
  import {
    CANNOT_REMOVE,
    EMPTY_QUEUE_ROW,
    followAllowed,
    interruptedReason,
    keepSameRows,
    liveQueueRow,
    plainFailureReason,
    queueRowStates,
    type QueueRowState,
  } from './lib/rowRun';
  import { tick } from 'svelte';
  import FileName from './FileName.svelte';
  import OutputsList from './OutputsList.svelte';
  import { type OutputGroup } from './lib/compareOutputs';
  import type { TrashErrorState } from './lib/trashOutputs';
  import type { ComparePick, ResultSummary } from './lib/types';
  import { formatDuration } from './lib/format';
  import { jobFailureSentence } from './lib/plainError';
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
    historyError?: string;
    openerError?: { jobId?: string; path?: string; error: unknown } | null;
    items: MediaItem[];
    jobs: JobRecord[];
    activeJobId: string;
    /** Live progress and step list of the active job, passed without remapping `jobs`. */
    activeProgress?: number | undefined;
    activeJobSteps?: readonly JobStep[];
    stepNameSettings?: StepNameSettings | undefined;
    showJobProgress?: boolean;
    showProgressNumbers?: boolean;
    savingJobIds?: ReadonlySet<string> | undefined;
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
    clearMedia: () => void;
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
    historyError = '',
    openerError = null,
    items,
    jobs,
    activeJobId,
    activeProgress = undefined,
    activeJobSteps = [],
    stepNameSettings = undefined,
    showJobProgress = true,
    showProgressNumbers = true,
    savingJobIds = undefined,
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
    clearMedia,
  }: Props = $props();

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
  const list = $derived(items);
  const jobList = $derived(jobs);
  const batchJobIds = $derived(engineJobIds);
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
      ),
    );
    return keptRows;
  });
  const activeMediaId = $derived(
    activeJobId ? (jobList.find((job) => job.id === activeJobId)?.media_id ?? '') : '',
  );
  /** The active job's row with its live progress and step: the one row a tick changes. */
  const liveRow = $derived(
    liveQueueRow(jobList, rows, activeJobId, {
      progress: activeProgress,
      steps: activeJobSteps,
      stepNameSettings,
      showProgressNumbers,
      savingJobIds,
    })?.state,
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

    if (event.key === 'ArrowRight' && target?.closest('.media-select')) {
      const removeBtn = rowEl.querySelector<HTMLButtonElement>('.remove');
      if (removeBtn) {
        event.preventDefault();
        removeBtn.focus();
      }
      return;
    }
    if (event.key === 'ArrowLeft' && target?.closest('.remove')) {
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
      label: 'Clear',
      disabled: Boolean(activeJobId),
      title: activeJobId ? 'Cannot clear the list while a queue runs.' : undefined,
      onSelect: clearMedia,
    },
  ]);
</script>

<aside class="media-pane pane" aria-label="Media" class:compact-hidden={compactHidden}>
  <!-- The tabs are the pane's heading; each shows how many items it holds. -->
  <div class="pane-heading" data-tauri-drag-region>
    <div
      class="view-switch pane-tabs"
      role="tablist"
      tabindex="-1"
      aria-label="Media"
      onkeydown={tabKey}
    >
      <button
        role="tab"
        aria-selected={tab === 'inputs'}
        tabindex={tab === 'inputs' ? 0 : -1}
        class:active={tab === 'inputs'}
        onclick={() => (tab = 'inputs')}
        >Inputs{#if list.length}{' '}<span class="tab-count">{list.length}</span>{/if}</button
      >
      <button
        role="tab"
        aria-selected={tab === 'outputs'}
        tabindex={tab === 'outputs' ? 0 : -1}
        class:active={tab === 'outputs'}
        onclick={() => (tab = 'outputs')}
        >Outputs{#if outputCount}{' '}<span class="tab-count">{outputCount}</span>{/if}</button
      >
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
      error={historyError}
      {openerError}
      bind:folded={foldedOutputs}
    />
  {:else if list.length === 0}
    <p class="media-empty">No files yet</p>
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
        {@const gap = gapBefore(index)}
        {@const isStop = drawnIndexes[index] === activeRowIndex}
        {#if gap}<div class="media-gap" aria-hidden="true" style:height="{gap}px"></div>{/if}
        <div
          class="media-row"
          role="listitem"
          data-media-id={media.id}
          aria-setsize={list.length}
          aria-posinset={drawnIndexes[index] + 1}
          class:selected={media.selected}
          class:running={run.kind === 'running'}
          class:several={run.lines.length > 1}
        >
          <button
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
              <strong><FileName name={media.name} /></strong>
              <span
                >{media.probe_status === 'pending'
                  ? 'Preparing preview…'
                  : media.probe_status === 'failed'
                    ? media.error
                    : media.width
                      ? `${media.width} × ${media.height}${media.kind === 'video' ? ` · ${formatDuration(media.duration_seconds)}` : ` · ${((media.width * media.height) / 1_000_000).toFixed(1)} MP`}`
                      : 'Preparing preview…'}</span
              >
              {#if media.hdr_format}<small class="queue-state">{media.hdr_format} HDR</small>{/if}
              {#if !inflight.has(media.id) && state.failed}<small
                  class="queue-state failed"
                  title={jobFailureSentence(state.failed.error_code, { name: media.name }) ||
                    plainFailureReason(state.failed.error) ||
                    undefined}>Could not finish</small
                >{:else if !inflight.has(media.id) && state.interrupted}<small
                  class="queue-state"
                  title={interruptedReason(state.interrupted.error)}>Interrupted</small
                >{:else if !inflight.has(media.id) && state.cancelled}<small
                  class="queue-state"
                  title={state.cancelled.error}>Cancelled</small
                >{/if}
              {#if run.lines.length}{#each run.lines as line, index (index)}<small
                    class="queue-state"
                    class:waiting={line.text.startsWith('Waiting') || line.text.startsWith('and ')}
                    title={line.title || undefined}>{line.text}</small
                  >{/each}{:else if run.text}<small
                  class="queue-state"
                  title={run.title || undefined}>{run.text}</small
                >{/if}
            </div>
          </button>
          <button
            type="button"
            class="remove"
            tabindex="-1"
            aria-disabled={state.worked || inflight.has(media.id) ? 'true' : undefined}
            title={state.worked || inflight.has(media.id) ? CANNOT_REMOVE : undefined}
            aria-label={`Remove ${media.name}`}
            {...state.worked || inflight.has(media.id) ? { 'aria-description': CANNOT_REMOVE } : {}}
            onclick={(event) => {
              event.stopPropagation();
              void removeRow(media.id, state.worked || inflight.has(media.id));
            }}
            ><svg
              xmlns="http://www.w3.org/2000/svg"
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2.5"
              stroke-linecap="round"
              stroke-linejoin="round"><path d="M18 6 6 18" /><path d="m6 6 12 12" /></svg
            ></button
          >
          {#if run.kind === 'running' && (media.id !== activeMediaId || showJobProgress)}
            <!-- Only running rows carry a progress bar, so a long list stays quiet for screen readers. -->
            <Progress
              class="row-progress"
              edge="bottom"
              label={`Progress of ${media.name}`}
              value={run.progress === null ? null : run.progress / 100}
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
  {/if}

  {#if list.length && tab === 'inputs'}
    <div class="media-actions">
      <button
        type="button"
        class="button"
        disabled={benchmarkRunning || locked}
        onclick={() => addFiles(false)}>Add files…</button
      >
      <button
        type="button"
        class="button"
        title="Add every image in a folder as a batch"
        disabled={benchmarkRunning || locked}
        onclick={addFolder}>Add folder…</button
      >
      <MoreMenu label="More media actions" items={mediaMoreItems} />
    </div>
  {/if}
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
