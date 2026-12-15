<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import EmptyState from './EmptyState.svelte';
  import FileName from './FileName.svelte';
  import Icon from './Icon.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { MAX_SLOTS, pickKey, pickKindBlock, type OutputGroup } from './lib/compareOutputs';
  import { OPENER_FEEDBACK_MS } from './lib/openers';
  import { imageFormatLabel, isSequenceName } from './lib/outputFormats';
  import { unfinishedLabel } from './lib/unfinished';
  import { editDimensions } from './lib/editing';
  import { followAllowed } from './lib/rowRun';
  import { formatBytes, formatDuration, formatVideoClock } from './lib/format';
  import { needThumbnail } from './lib/needThumbnail';
  import { skippedFixLines } from './lib/results';
  import type { ComparePick, MediaItem, ResultSummary } from './lib/types';
  export let groups: OutputGroup[];
  export let thumbnailsActive = false;
  export let requestThumbnail: ((media: MediaItem) => void) | undefined = undefined;
  export let picks: ComparePick[];
  export let togglePick: (pick: ComparePick) => void;
  export let clearPicks: () => void;
  export let clearOutputs: () => void;
  /** The row the centre pane shows now, if it shows one of these. */
  export let shown: ComparePick | null = null;
  export let showResult: (pick: ComparePick) => void;
  export let openCompare: () => void;
  export let compareActive: boolean;
  export let error = '';
  export let revealResult: ((path: string) => Promise<void>) | undefined = undefined;
  export let openResult: ((path: string) => Promise<void>) | undefined = undefined;
  /** External opener failure (e.g. from the status bar's Reveal/Open) shown on the matching card. */
  export let openerError: { jobId?: string; path?: string; error: unknown } | null = null;
  /** Inputs the user closed; kept by the parent so the choice outlives a visit to the Inputs tab. */
  export let folded = new Set<string>();

  let rowOpenerFeedback: { jobId: string; error: unknown } | null = null;
  let rowOpenerTimer: ReturnType<typeof setTimeout> | undefined;

  function clearRowOpenerFeedback(): void {
    if (rowOpenerTimer) clearTimeout(rowOpenerTimer);
    rowOpenerTimer = undefined;
    rowOpenerFeedback = null;
  }

  function scheduleRowOpenerClear(): void {
    if (rowOpenerTimer) clearTimeout(rowOpenerTimer);
    rowOpenerTimer = setTimeout(clearRowOpenerFeedback, OPENER_FEEDBACK_MS);
  }

  async function runRowOpener(
    jobId: string,
    path: string,
    action: (target: string) => Promise<void>,
  ): Promise<void> {
    try {
      await action(path);
      if (rowOpenerFeedback?.jobId === jobId) clearRowOpenerFeedback();
    } catch (caught) {
      rowOpenerFeedback = { jobId, error: caught };
      scheduleRowOpenerClear();
    }
  }

  function cardOpenerError(
    result: ResultSummary | null,
    local: { jobId: string; error: unknown } | null,
    external: { jobId?: string; path?: string; error: unknown } | null,
  ): unknown {
    if (!result) return null;
    if (local?.jobId === result.job_id) return local.error;
    if (
      external &&
      ((external.jobId && external.jobId === result.job_id) ||
        (external.path && external.path === result.output_path))
    ) {
      return external.error;
    }
    return null;
  }

  onDestroy(clearRowOpenerFeedback);
  function fold(id: string): void {
    folded = new Set(folded);
    if (folded.has(id)) folded.delete(id);
    else folded.add(id);
  }

  /** When the user last used the list; a new result scrolls into view only after 10 s of calm. */
  let usedAt = -Infinity;
  const used = () => (usedAt = Date.now());
  let listEl: HTMLElement | undefined;
  let seen: Map<string, Set<string>> | null = null;
  $: void noteResults(groups);
  /** A result that arrives opens its input's group and, if the list is left alone, shows it. */
  async function noteResults(current: OutputGroup[]): Promise<void> {
    const before = seen;
    if (current.length) {
      seen = new Map(
        current.map((g) => [g.media.id, new Set(g.outputs.map((o) => o.result.job_id))]),
      );
    }
    if (!before) return;
    const fresh = current.filter((group) =>
      group.outputs.some((output) => !before.get(group.media.id)?.has(output.result.job_id)),
    );
    if (!fresh.length) return;
    if (fresh.some((group) => folded.has(group.media.id)))
      folded = new Set([...folded].filter((id) => !fresh.some((group) => group.media.id === id)));
    if (!followAllowed(usedAt, Date.now())) return;
    await tick();
    listEl
      ?.querySelector<HTMLElement>(`[data-group="${CSS.escape(fresh[0].media.id)}"]`)
      ?.scrollIntoView?.({ block: 'nearest' });
  }
  $: slot = (pick: ComparePick) => picks.findIndex((entry) => pickKey(entry) === pickKey(pick)) + 1;
  const capitalize = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
  /** What a result row says under its model: settings for an upscale, the edit size for an Edit. */
  function detail(result: ResultSummary, source: MediaItem): string {
    const [width, height] =
      result.kind === 'edit' && result.masked && source.width && source.height
        ? [source.width, source.height]
        : result.kind === 'edit' && result.max_dimension
          ? editDimensions(source.width, source.height, result.max_dimension)
          : [0, 0];
    const unfinished = unfinishedLabel(result, source.duration_seconds, source.fps);
    return [
      unfinished,
      result.notes.includes('no model ran.') ? '' : capitalize(result.ui?.quality ?? ''),
      result.scale ? `${result.scale}×` : '',
      width ? `${width} × ${height}` : '',
      result.kind !== 'video' ? imageFormatLabel(result.output_name || result.output_path) : '',
      !unfinished && result.kind === 'video' && result.output_duration_seconds
        ? formatVideoClock(result.output_duration_seconds)
        : '',
      result.kind === 'video' && result.output_fps
        ? `${Number(result.output_fps.toFixed(2))} fps`
        : '',
      result.kind === 'video' && result.size_bytes ? formatBytes(result.size_bytes) : '',
      // An image sequence is a folder: the row names it.
      result.kind === 'video' && isSequenceName(result.output_name) ? result.output_name : '',
      result.kind !== 'video' && result.elapsed_seconds
        ? formatDuration(result.elapsed_seconds)
        : '',
      result.available ? '' : 'File missing',
    ]
      .filter(Boolean)
      .join(' · ');
  }
  /** The instruction of an Edit as the row's tooltip, cut at a length a tooltip can show. */
  const promptTip = (result: ResultSummary | null) =>
    result?.prompt
      ? result.prompt.length > 120
        ? `${result.prompt.slice(0, 120)}…`
        : result.prompt
      : '';
  const editDetails = (result: ResultSummary | null) => {
    if (!result) return '';
    const refs = result.references ?? 0;
    return [
      result.masked ? 'Mask' : '',
      refs > 0 ? `${refs} ${refs === 1 ? 'reference' : 'references'}` : '',
    ]
      .filter(Boolean)
      .join(' · ');
  };
  /** What a click on a row does: it shows the result (or the original) in the centre. */
  const rowTip = (result: ResultSummary | null) =>
    [
      result ? 'Show this result' : 'Show the original',
      promptTip(result),
      editDetails(result),
      result?.kind === 'video' && result.elapsed_seconds
        ? `Took ${formatDuration(result.elapsed_seconds)}`
        : '',
    ]
      .filter(Boolean)
      .join('\n');
  const pickTip = (n: number, count: number, unavailable: boolean) =>
    n > 0
      ? `Picked for Compare, slot ${n}`
      : unavailable
        ? 'File missing'
        : count >= MAX_SLOTS
          ? 'Compare holds 4 at most. Unpick one first.'
          : 'Pick for Compare';
  $: media = groups.map((group) => group.media);
  $: kindBlock = (pick: ComparePick) => pickKindBlock(picks, pick, media);
  /** Space on a focused row picks it; Enter and a click show it. */
  function rowKey(event: KeyboardEvent, pick: ComparePick, unavailable: boolean): void {
    if (event.key !== ' ') return;
    event.preventDefault();
    if (!unavailable && !kindBlock(pick) && (slot(pick) || picks.length < MAX_SLOTS))
      togglePick(pick);
  }

  let activeKey = '';
  $: allOutputKeys = groups.flatMap((group) =>
    folded.has(group.media.id)
      ? []
      : [pickKey(group.original), ...group.outputs.map((entry) => pickKey(entry.pick))],
  );
  $: stopKey =
    (activeKey && allOutputKeys.includes(activeKey) ? activeKey : '') ||
    (shown && allOutputKeys.includes(pickKey(shown)) ? pickKey(shown) : '') ||
    allOutputKeys[0] ||
    '';

  function outputsKeydown(event: KeyboardEvent): void {
    used();
    if (!listEl) return;
    const target = event.target as HTMLElement | null;
    if (!target) return;
    const isSelect = target.classList.contains('media-select');
    const isPickBox = target.classList.contains('pick-box');
    const isToggle = target.classList.contains('group-toggle');
    if (!isSelect && !isPickBox && !isToggle) return;

    if (event.key === 'ArrowRight' && isSelect) {
      const box = target
        .closest('.media-row')
        ?.querySelector<HTMLButtonElement>('.pick-box:not(:disabled)');
      if (box) {
        event.preventDefault();
        box.focus();
      }
      return;
    }
    if (event.key === 'ArrowLeft' && isPickBox) {
      const select = target
        .closest('.media-row')
        ?.querySelector<HTMLButtonElement>('.media-select');
      if (select) {
        event.preventDefault();
        select.focus();
      }
      return;
    }

    if (!['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) return;
    const selects = [...listEl.querySelectorAll<HTMLButtonElement>('.media-select')];
    if (!selects.length) return;
    event.preventDefault();
    const currentBtn =
      target.closest('.media-row')?.querySelector<HTMLButtonElement>('.media-select') ?? null;
    const current = currentBtn ? selects.indexOf(currentBtn) : -1;
    let next = 0;
    if (event.key === 'Home') next = 0;
    else if (event.key === 'End') next = selects.length - 1;
    else if (current < 0) next = event.key === 'ArrowUp' ? selects.length - 1 : 0;
    else
      next = Math.max(
        0,
        Math.min(selects.length - 1, current + (event.key === 'ArrowDown' ? 1 : -1)),
      );
    const nextBtn = selects[next];
    if (!nextBtn) return;
    activeKey = nextBtn.dataset.pickKey ?? '';
    nextBtn.scrollIntoView?.({ block: 'nearest' });
    nextBtn.focus();
  }
</script>

{#if error}<EmptyState title="Could not load outputs" line={error} tone="error" />
{:else if groups.length === 0}<EmptyState
    title="No results yet"
    line="Results appear here as they finish."
  />
{:else}
  <!-- The list only notes that the user is working in it; every action is on a button. -->
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <div
    class="media-list outputs-list"
    role="group"
    aria-label="Outputs"
    bind:this={listEl}
    on:wheel|passive={used}
    on:touchstart|passive={used}
    on:pointerdown={used}
    on:keydown={outputsKeydown}
  >
    {#each groups as group (group.media.id)}
      <div class="group-head" data-group={group.media.id}>
        <button
          class="group-toggle"
          aria-expanded={!folded.has(group.media.id)}
          title={folded.has(group.media.id) ? 'Show outputs' : 'Hide outputs'}
          on:click={() => fold(group.media.id)}
          ><i class="chevron" class:closed={folded.has(group.media.id)} aria-hidden="true"
          ></i><strong><FileName name={group.media.name} /></strong><span
            >{group.outputs.length} {group.outputs.length === 1 ? 'output' : 'outputs'}</span
          ></button
        >
      </div>
      {#if !folded.has(group.media.id)}
        {#each [{ pick: group.original, result: null }, ...group.outputs] as entry (pickKey(entry.pick))}
          {@const key = pickKey(entry.pick)}
          {@const isStop = key === stopKey}
          {@const n = slot(entry.pick)}
          <!-- Rows read like the Inputs list; a click shows the result, the box at the end picks it. -->
          <div class="media-row" class:selected={shown !== null && pickKey(shown) === key}>
            <button
              class="media-select"
              type="button"
              tabindex={isStop ? 0 : -1}
              data-pick-key={key}
              title={rowTip(entry.result)}
              on:focus={() => (activeKey = key)}
              on:click={() => {
                activeKey = key;
                showResult(entry.pick);
              }}
              on:keydown={(event) =>
                rowKey(event, entry.pick, !n && entry.result?.available === false)}
              on:keyup={(event) => event.key === ' ' && event.preventDefault()}
            >
              <span class="visually-hidden">Show </span>
              <div
                class="thumb"
                aria-hidden="true"
                use:needThumbnail={{
                  media: group.media,
                  active: thumbnailsActive,
                  request: requestThumbnail,
                }}
              >
                {#if group.media.preview_data_url}<img
                    src={group.media.preview_data_url}
                    alt=""
                    on:error={() => requestThumbnail?.(group.media)}
                  />{:else}<Icon
                    name={group.media.kind === 'video' ? 'video' : 'image'}
                    size={16}
                  />{/if}
              </div>
              <div class="media-copy">
                <strong>{entry.result?.model_label || 'Original'}</strong>
                <span
                  >{entry.result
                    ? detail(entry.result, group.media)
                    : `${group.media.width} × ${group.media.height}`}</span
                >
                {#each skippedFixLines(entry.result) as line}
                  <span class="status-note">{line}</span>
                {/each}
              </div>
              <span class="visually-hidden">, {group.media.name}</span>
            </button>
            {#if entry.result && (revealResult || openResult || cardOpenerError(entry.result, rowOpenerFeedback, openerError))}
              {@const cardErr = cardOpenerError(entry.result, rowOpenerFeedback, openerError)}
              {#if cardErr}
                <div class="row-opener-status">
                  <OpenerFeedback
                    error={cardErr}
                    kind="file"
                    onCopied={() => {
                      if (rowOpenerFeedback?.jobId === entry.result?.job_id) {
                        scheduleRowOpenerClear();
                      }
                    }}
                  />
                </div>
              {:else if entry.result.available !== false}
                <div class="row-opener-actions">
                  {#if revealResult}
                    <button
                      type="button"
                      class="link-button"
                      on:click={() =>
                        void runRowOpener(
                          entry.result.job_id,
                          entry.result.output_path,
                          revealResult,
                        )}>Reveal</button
                    >
                  {/if}
                  {#if openResult}
                    <button
                      type="button"
                      class="link-button"
                      on:click={() =>
                        void runRowOpener(
                          entry.result.job_id,
                          entry.result.output_path,
                          openResult,
                        )}>Open</button
                    >
                  {/if}
                </div>
              {/if}
            {/if}
            <button
              class="pick-box"
              class:on={n > 0}
              type="button"
              role="checkbox"
              tabindex={isStop ? 0 : -1}
              aria-checked={n > 0}
              aria-label={`${entry.result?.model_label ?? 'Original'}, ${group.media.name}`}
              title={kindBlock(entry.pick) ||
                pickTip(n, picks.length, entry.result?.available === false)}
              disabled={Boolean(kindBlock(entry.pick)) ||
                (!n && (picks.length >= MAX_SLOTS || entry.result?.available === false))}
              on:focus={() => (activeKey = key)}
              on:click={() => {
                activeKey = key;
                togglePick(entry.pick);
              }}
              >{#if n}<b class="slot-number">{n}</b>{/if}</button
            >
          </div>
        {/each}
      {/if}
    {/each}
  </div>
  <div class="media-actions compare-bar" class:comparing={picks.length >= 2 && !compareActive}>
    {#if picks.length >= 2 && !compareActive}<button class="button" on:click={openCompare}
        >Compare these {picks.length}</button
      >{/if}<button class="button" on:click={clearOutputs}>Clear</button>
    {#if picks.length}<span
        >{picks.length} of 4 chosen ·
        <button class="link-button" on:click={clearPicks}>Unpick all</button></span
      >{/if}
  </div>
{/if}

<style>
  .group-head {
    position: sticky;
    top: 0;
    background: var(--panel);
    z-index: 1;
    padding: var(--space-4) 0 var(--space-1);
  }
  /* The whole stripe is the control: it takes the Inputs rows' hover and the shared focus ring. */
  .group-toggle {
    display: flex;
    align-items: center;
    gap: var(--space-4);
    width: 100%;
    min-width: 0;
    text-align: left;
    cursor: pointer;
    border: 0;
    border-radius: var(--radius);
    background: transparent;
    padding: var(--space-3) 10px;
  }
  .group-toggle:hover {
    background: var(--row-hover);
  }
  /* A triangle as tall as the lower-case letters beside it, pointing down when open. */
  .chevron {
    flex: none;
    width: 0;
    height: 0;
    border-style: solid;
    border-color: var(--secondary) transparent transparent;
    border-width: 0.5em 0.3em 0 0.3em;
    font-size: var(--text-md);
  }
  .chevron.closed {
    border-color: transparent transparent transparent var(--secondary);
    border-width: 0.3em 0 0.3em 0.5em;
  }
  /* Group headers read like the inspector's section labels. */
  .group-toggle strong {
    flex: 1;
    min-width: 0;
    font-size: var(--text-md);
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .group-toggle span {
    color: var(--secondary);
    font-size: var(--text-md);
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .media-select {
    cursor: pointer;
  }
  .media-copy .status-note {
    color: var(--text);
    font-size: var(--text-sm);
    white-space: normal;
    line-height: 1.35;
  }
  .row-opener-actions,
  .row-opener-status {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    flex: none;
  }
  /* The box at the row's end: empty until picked, then the slot number, like a checkbox. */
  .pick-box {
    flex: none;
    width: 24px;
    height: 24px;
    display: grid;
    place-items: center;
    padding: 0;
    border: 1px solid var(--accent-line);
    border-radius: var(--radius);
    background: transparent;
    color: inherit;
    cursor: pointer;
  }
  .pick-box:hover:not(:disabled) {
    border-color: var(--text);
  }
  .pick-box.on {
    background: var(--row-selected);
  }
  .pick-box:disabled {
    opacity: 0.45;
    cursor: default;
  }
  /* Keep the two-column foot layout; MediaQueue's .media-actions uses three columns for More.
     With Compare offered it takes the free width and Clear only its own; the count line spans
     both columns. Labels stay on one line. */
  .compare-bar {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .compare-bar.comparing {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .compare-bar .button {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .compare-bar span {
    grid-column: 1 / -1;
    color: var(--secondary);
    font-size: var(--text-md);
  }
</style>
