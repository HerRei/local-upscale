<script lang="ts">
  import { tick } from 'svelte';
  import FileName from './FileName.svelte';
  import { MAX_SLOTS, pickKey, pickKindBlock, type OutputGroup } from './lib/compareOutputs';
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
  /** Inputs the user closed; kept by the parent so the choice outlives a visit to the Inputs tab. */
  export let folded = new Set<string>();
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
</script>

{#if error}<div class="empty-card" role="alert">Could not load outputs: {error}</div>
{:else if groups.length === 0}<p class="outputs-empty">Results appear here as they finish.</p>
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
    on:keydown={used}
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
          {@const n = slot(entry.pick)}
          <!-- Rows read like the Inputs list; a click shows the result, the box at the end picks it. -->
          <div
            class="media-row"
            class:selected={shown !== null && pickKey(shown) === pickKey(entry.pick)}
          >
            <button
              class="media-select"
              type="button"
              title={rowTip(entry.result)}
              on:click={() => showResult(entry.pick)}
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
                  />{:else}<span>{group.media.kind === 'video' ? 'VID' : 'IMG'}</span>{/if}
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
            <button
              class="pick-box"
              class:on={n > 0}
              type="button"
              role="checkbox"
              aria-checked={n > 0}
              aria-label={`${entry.result?.model_label ?? 'Original'}, ${group.media.name}`}
              title={kindBlock(entry.pick) ||
                pickTip(n, picks.length, entry.result?.available === false)}
              disabled={Boolean(kindBlock(entry.pick)) ||
                (!n && (picks.length >= MAX_SLOTS || entry.result?.available === false))}
              on:click={() => togglePick(entry.pick)}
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
  .outputs-empty {
    margin: 0;
    padding: var(--space-6) var(--space-5);
    color: var(--secondary);
    font-size: var(--text-md);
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
  /* With Compare offered it takes the free width and Clear only its own; the count line spans
     both columns. Labels stay on one line. */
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
