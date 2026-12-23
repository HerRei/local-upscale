<script lang="ts">
  import { onDestroy, tick } from 'svelte';
  import EmptyState from './EmptyState.svelte';
  import FileName from './FileName.svelte';
  import Icon from './Icon.svelte';
  import InlineMessage from './InlineMessage.svelte';
  import MoreMenu, { type MoreMenuItem } from './MoreMenu.svelte';
  import OpenerFeedback from './OpenerFeedback.svelte';
  import { MAX_SLOTS, pickKey, pickKindBlock, type OutputGroup } from './lib/compareOutputs';
  import { OPENER_FEEDBACK_MS } from './lib/openers';
  import {
    imageFormatLabel,
    isSequenceName,
    resultActionLabels,
    trashName,
  } from './lib/outputFormats';
  import { fileManagerName, systemPlatform } from './lib/platform';
  import {
    isTrashShortcut,
    outputDisplayName,
    trashErrorMessage,
    type TrashErrorState,
  } from './lib/trashOutputs';
  import { unfinishedLabel } from './lib/unfinished';
  import { editDimensions } from './lib/editing';
  import { followAllowed } from './lib/rowRun';
  import { formatBytes, formatDuration, formatVideoClock } from './lib/format';
  import { formatNumber, t, type Translator } from './lib/i18n';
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
  export let pickNote = '';
  export let error = '';
  let localPickNote = '';
  $: displayedPickNote = pickNote || localPickNote;
  export let revealResult: ((path: string) => Promise<void>) | undefined = undefined;
  export let revealTrashFolder: ((path: string) => Promise<void>) | undefined = undefined;
  export let openResult: ((path: string) => Promise<void>) | undefined = undefined;
  export let trashResult:
    ((mediaId: string, result: ResultSummary) => Promise<void> | void) | undefined = undefined;
  export let retryTrashResult:
    ((mediaId: string, result: ResultSummary) => Promise<void> | void) | undefined = undefined;
  export let hideResult:
    ((mediaId: string, result: ResultSummary) => Promise<void> | void) | undefined = undefined;
  export let trashAllOutputs: (() => void) | undefined = undefined;
  export let trashBlockReason: ((result: ResultSummary) => string) | undefined = undefined;
  export let trashError: TrashErrorState | null = null;
  export let onShowTrashDetails: ((error: TrashErrorState) => void) | undefined = undefined;
  export let queueRunning = false;
  export let trashingAll = false;
  export let trashingJobIds: ReadonlySet<string> = new Set();
  /** External opener failure (e.g. from the status bar's Reveal/Open) shown on the matching card. */
  export let openerError: { jobId?: string; path?: string; error: unknown } | null = null;
  /** Inputs the user closed; kept by the parent so the choice outlives a visit to the Inputs tab. */
  export let folded = new Set<string>();

  const platform = systemPlatform();
  $: trashWord = trashName(platform, $t);
  $: revealLabel = resultActionLabels('', fileManagerName(platform), $t).reveal;
  let inlineDetailsJobId = '';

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
  const fmtInt = (n: number) => formatNumber(n, { useGrouping: false });
  function qualityLabel(quality: string | undefined, tr: Translator): string {
    if (!quality) return '';
    if (quality === 'quick') return tr('benchmark.role.quick');
    if (quality === 'best') return tr('benchmark.role.best');
    if (quality === 'custom') return tr('outputs.quality.custom');
    return capitalize(quality);
  }
  /** What a result row says under its model: settings for an upscale, the edit size for an Edit. */
  function detail(result: ResultSummary, source: MediaItem, tr: Translator): string {
    const [width, height] =
      result.kind === 'edit' && result.masked && source.width && source.height
        ? [source.width, source.height]
        : result.kind === 'edit' && result.max_dimension
          ? editDimensions(source.width, source.height, result.max_dimension)
          : [0, 0];
    const unfinished = unfinishedLabel(result, source.duration_seconds, source.fps, tr);
    return [
      unfinished,
      result.notes.includes('no model ran.') ? '' : qualityLabel(result.ui?.quality, tr),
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
      result.available ? '' : tr('compare.slot.fileMissing'),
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
  const editDetails = (result: ResultSummary | null, tr: Translator) => {
    if (!result) return '';
    const refs = result.references ?? 0;
    return [
      result.masked ? tr('outputs.mask') : '',
      refs > 0 ? tr('outputs.referenceCount', { count: refs, formatted: fmtInt(refs) }) : '',
    ]
      .filter(Boolean)
      .join(' · ');
  };
  /** What a click on a row does: it shows the result (or the original) in the centre. */
  const rowTip = (result: ResultSummary | null, tr: Translator) =>
    [
      result ? tr('compare.slot.showResultTitle') : tr('outputs.showOriginalTitle'),
      promptTip(result),
      editDetails(result, tr),
      result?.kind === 'video' && result.elapsed_seconds
        ? tr('outputs.tookDuration', { duration: formatDuration(result.elapsed_seconds) })
        : '',
    ]
      .filter(Boolean)
      .join('\n');
  const pickTip = (n: number, count: number, unavailable: boolean, tr: Translator) =>
    n > 0
      ? tr('outputs.pickedSlotTitle', { slot: fmtInt(n) })
      : unavailable
        ? tr('compare.slot.fileMissing')
        : count >= MAX_SLOTS
          ? tr('outputs.maxSlotsTitle')
          : tr('outputs.pickForCompareTitle');
  $: media = groups.map((group) => group.media);
  $: kindBlock = (pick: ComparePick) => pickKindBlock(picks, pick, media, $t);
  $: movableCount = groups.reduce(
    (count, group) =>
      count +
      group.outputs.filter(
        (entry) => entry.result.available !== false && !(trashBlockReason?.(entry.result) ?? ''),
      ).length,
    0,
  );
  $: outputMoreItems = ((): MoreMenuItem[] => [
    {
      id: 'clear-outputs',
      label: $t('outputs.moreMenu.clearList'),
      disabled: queueRunning,
      title: queueRunning ? $t('shell.media.clearDisabledTitle') : undefined,
      onSelect: clearOutputs,
    },
    {
      id: 'trash-all-outputs',
      label:
        movableCount > 0
          ? $t('outputs.moreMenu.moveAllCount', { count: fmtInt(movableCount), trash: trashWord })
          : $t('outputs.moreMenu.moveAll', { trash: trashWord }),
      danger: true,
      separatorBefore: true,
      disabled: queueRunning || movableCount === 0 || trashingAll,
      title: queueRunning
        ? $t('outputs.moreMenu.cannotMoveRunning')
        : movableCount === 0
          ? $t('outputs.moreMenu.noneMovable', { trash: trashWord })
          : undefined,
      onSelect: () => trashAllOutputs?.(),
    },
  ])();

  async function triggerRowTrash(
    mediaId: string,
    result: ResultSummary,
    retry = false,
  ): Promise<void> {
    const isMissing = result.available === false;
    if (!isMissing && (trashBlockReason?.(result) ?? '')) return;
    if (trashingJobIds.has(result.job_id)) return;
    const hadFocus = Boolean(
      listEl &&
      document.activeElement instanceof HTMLElement &&
      listEl.contains(document.activeElement),
    );
    const beforeSelects = hadFocus
      ? [...listEl!.querySelectorAll<HTMLButtonElement>('.media-select')]
      : [];
    const focusedSelect = hadFocus
      ? (document.activeElement as HTMLElement)
          .closest('.media-row')
          ?.querySelector<HTMLButtonElement>('.media-select')
      : null;
    const beforeIndex = focusedSelect ? beforeSelects.indexOf(focusedSelect) : -1;
    if (isMissing) {
      await hideResult?.(mediaId, result);
    } else if (retry && retryTrashResult) {
      await retryTrashResult(mediaId, result);
    } else {
      await trashResult?.(mediaId, result);
    }
    if (!hadFocus || beforeIndex < 0) return;
    await tick();
    if (!listEl) return;
    if (document.activeElement && document.activeElement !== document.body) return;
    const afterSelects = [...listEl.querySelectorAll<HTMLButtonElement>('.media-select')];
    const target = afterSelects[Math.min(beforeIndex, afterSelects.length - 1)];
    if (target) {
      activeKey = target.dataset.pickKey ?? '';
      target.focus();
    }
  }

  function attemptTogglePick(pick: ComparePick, unavailable: boolean): void {
    if (unavailable) return;
    const blocked = kindBlock(pick);
    if (blocked) {
      localPickNote = blocked;
      return;
    }
    if (!slot(pick) && picks.length >= MAX_SLOTS) {
      localPickNote = $t('outputs.maxSlotsTitle');
      return;
    }
    localPickNote = '';
    togglePick(pick);
  }

  /** Space on a focused row picks it; Enter and a click show it; ⌘⌫ / Delete moves a result to Trash. */
  function rowKey(
    event: KeyboardEvent,
    pick: ComparePick,
    unavailable: boolean,
    mediaId: string,
    result: ResultSummary | null,
  ): void {
    if (result && isTrashShortcut(event, platform)) {
      event.preventDefault();
      void triggerRowTrash(mediaId, result);
      return;
    }
    if (event.key !== ' ') return;
    event.preventDefault();
    attemptTogglePick(pick, unavailable);
  }

  function rowControlKey(
    event: KeyboardEvent,
    mediaId: string,
    result: ResultSummary | null,
  ): void {
    if (result && isTrashShortcut(event, platform)) {
      event.preventDefault();
      void triggerRowTrash(mediaId, result);
    }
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
    const isTrash = target.classList.contains('row-trash');
    const isPickBox = target.classList.contains('pick-box');
    const isToggle = target.classList.contains('group-toggle');
    if (!isSelect && !isTrash && !isPickBox && !isToggle) return;

    if (event.key === 'ArrowRight' && isSelect) {
      const rowEl = target.closest('.media-row');
      const next =
        rowEl?.querySelector<HTMLButtonElement>('.row-trash:not(:disabled)') ??
        rowEl?.querySelector<HTMLButtonElement>('.pick-box:not(:disabled)');
      if (next) {
        event.preventDefault();
        next.focus();
      }
      return;
    }
    if (event.key === 'ArrowRight' && isTrash) {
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
      const rowEl = target.closest('.media-row');
      const prev =
        rowEl?.querySelector<HTMLButtonElement>('.row-trash:not(:disabled)') ??
        rowEl?.querySelector<HTMLButtonElement>('.media-select');
      if (prev) {
        event.preventDefault();
        prev.focus();
      }
      return;
    }
    if (event.key === 'ArrowLeft' && isTrash) {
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

{#if error}<EmptyState title={$t('outputs.error.loadTitle')} line={error} tone="error" />
{:else if groups.length === 0}<EmptyState
    title={$t('benchmark.leaderboard.noResults')}
    line={$t('outputs.empty.line')}
  />
{:else}
  <!-- The list only notes that the user is working in it; every action is on a button. -->
  <!-- svelte-ignore a11y_no_noninteractive_element_interactions -->
  <div
    class="media-list outputs-list"
    role="group"
    aria-label={$t('shell.media.outputsTab')}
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
          title={folded.has(group.media.id)
            ? $t('outputs.group.showTitle')
            : $t('outputs.group.hideTitle')}
          on:click={() => fold(group.media.id)}
        >
          <i class="chevron" class:closed={folded.has(group.media.id)} aria-hidden="true"
          ></i><strong><FileName name={group.media.name} /></strong><span>
            {$t('outputs.group.count', {
              count: group.outputs.length,
              formatted: fmtInt(group.outputs.length),
            })}
          </span>
        </button>
      </div>
      {#if !folded.has(group.media.id)}
        {#each [{ pick: group.original, result: null }, ...group.outputs] as entry (pickKey(entry.pick))}
          {@const key = pickKey(entry.pick)}
          {@const isStop = key === stopKey}
          {@const n = slot(entry.pick)}
          {@const cardErr = entry.result
            ? cardOpenerError(entry.result, rowOpenerFeedback, openerError)
            : null}
          <!-- Rows read like the Inputs list; a click shows the result, the box at the end picks it. -->
          <div class="media-row" class:selected={shown !== null && pickKey(shown) === key}>
            <button
              class="media-select"
              type="button"
              tabindex={isStop ? 0 : -1}
              data-pick-key={key}
              title={rowTip(entry.result, $t)}
              on:focus={() => (activeKey = key)}
              on:click={() => {
                activeKey = key;
                if (compareActive) {
                  attemptTogglePick(entry.pick, !n && entry.result?.available === false);
                } else {
                  showResult(entry.pick);
                }
              }}
              on:keydown={(event) =>
                rowKey(
                  event,
                  entry.pick,
                  !n && entry.result?.available === false,
                  group.media.id,
                  entry.result,
                )}
              on:keyup={(event) => event.key === ' ' && event.preventDefault()}
            >
              <span class="visually-hidden">{$t('outputs.row.showPrefix')} </span>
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
                <strong>{entry.result?.model_label || $t('modelExample.original')}</strong>
                <span>
                  {entry.result
                    ? detail(entry.result, group.media, $t)
                    : `${group.media.width} × ${group.media.height}`}
                </span>
                {#if entry.result?.prompt?.trim()}
                  <span class="edit-prompt">{entry.result.prompt.replace(/\s+/g, ' ').trim()}</span>
                {/if}
                {#each skippedFixLines(entry.result, $t) as line}
                  <span class="status-note">{line}</span>
                {/each}
              </div>
              <span class="visually-hidden">, {group.media.name}</span>
            </button>
            {#if entry.result && !cardErr && (revealResult || openResult) && entry.result.available !== false}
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
                      )}
                  >
                    {$t('settings.storage.dataFolder.reveal')}
                  </button>
                {/if}
                {#if openResult}
                  <button
                    type="button"
                    class="link-button"
                    on:click={() =>
                      void runRowOpener(entry.result.job_id, entry.result.output_path, openResult)}
                  >
                    {$t('outputs.row.open')}
                  </button>
                {/if}
              </div>
            {/if}
            {#if entry.result}
              {@const isMissing = entry.result.available === false}
              {@const blockReason = isMissing ? '' : (trashBlockReason?.(entry.result) ?? '')}
              {@const trashLabel = isMissing
                ? $t('outputs.row.removeFromList')
                : $t('outputs.row.moveToTrash', {
                    name: outputDisplayName(entry.result, $t),
                    trash: trashWord,
                  })}
              <span class="row-trash-wrap">
                <button
                  class="icon-button row-trash"
                  type="button"
                  tabindex="-1"
                  aria-label={trashLabel}
                  title={blockReason || trashLabel}
                  disabled={Boolean(blockReason) || trashingJobIds.has(entry.result.job_id)}
                  on:focus={() => (activeKey = key)}
                  on:keydown={(event) => rowControlKey(event, group.media.id, entry.result)}
                  on:click={(event) => {
                    event.stopPropagation();
                    void triggerRowTrash(group.media.id, entry.result);
                  }}
                >
                  <Icon name={isMissing ? 'close' : 'trash'} size={12} />
                </button>
              </span>
            {/if}
            <button
              class="pick-box"
              class:on={n > 0}
              type="button"
              role="checkbox"
              tabindex={isStop ? 0 : -1}
              aria-checked={n > 0}
              aria-label={`${entry.result?.model_label ?? $t('modelExample.original')}, ${group.media.name}`}
              title={kindBlock(entry.pick) ||
                pickTip(n, picks.length, entry.result?.available === false, $t)}
              disabled={Boolean(kindBlock(entry.pick)) ||
                (!n && (picks.length >= MAX_SLOTS || entry.result?.available === false))}
              on:focus={() => (activeKey = key)}
              on:keydown={(event) => rowControlKey(event, group.media.id, entry.result)}
              on:click={() => {
                activeKey = key;
                localPickNote = '';
                togglePick(entry.pick);
              }}
            >
              {#if n}<b class="slot-number">{n}</b>{/if}
            </button>
          </div>
          {#if entry.result && cardErr}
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
          {/if}
          {#if entry.result && trashError && trashError.jobId === entry.result.job_id && trashError.source !== 'statusbar'}
            {@const revealTarget = revealTrashFolder ?? revealResult}
            <div class="row-trash-error">
              <InlineMessage
                message={trashErrorMessage(trashError, trashWord, $t)}
                raw={trashError.kind === 'error' ? trashError.raw : ''}
                actionLabel={trashError.kind === 'no_trash' && revealTarget ? revealLabel : ''}
                onAction={trashError.kind === 'no_trash' && revealTarget
                  ? () =>
                      void runRowOpener(entry.result.job_id, entry.result.output_path, revealTarget)
                  : undefined}
                onTryAgain={trashError.kind === 'in_use'
                  ? () => void triggerRowTrash(group.media.id, entry.result, true)
                  : undefined}
                onDetails={trashError.kind === 'error'
                  ? () => {
                      if (onShowTrashDetails) {
                        onShowTrashDetails(trashError);
                      } else {
                        inlineDetailsJobId =
                          inlineDetailsJobId === entry.result.job_id ? '' : entry.result.job_id;
                      }
                    }
                  : undefined}
              />
              {#if trashError.kind === 'error' && !onShowTrashDetails && inlineDetailsJobId === entry.result.job_id && trashError.raw}
                <pre class="row-trash-details">{String(trashError.raw)}</pre>
              {/if}
            </div>
          {/if}
        {/each}
      {/if}
    {/each}
  </div>
  {#if displayedPickNote}
    <p class="compare-pick-note" role="status">{displayedPickNote}</p>
  {/if}
  <div
    class="media-actions compare-bar"
    class:comparing={picks.length >= 2 && !compareActive}
    class:compare-active={compareActive}
  >
    {#if !compareActive}
      {#if picks.length >= 2}<button class="button" on:click={openCompare}>
          {$t('outputs.compareThese', { count: fmtInt(picks.length) })}
        </button>{:else}<span class="compare-hint">{$t('outputs.tickTwoToCompare')}</span>{/if}
    {/if}<MoreMenu label={$t('outputs.moreMenu.aria')} items={outputMoreItems} />
    {#if picks.length}<span>
        {$t('outputs.chosenOf', { count: fmtInt(picks.length) })} ·
        <button class="link-button" on:click={clearPicks}>{$t('outputs.unpickAll')}</button>
      </span>{/if}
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
  .row-opener-actions {
    display: flex;
    align-items: center;
    gap: var(--space-3);
    flex: none;
  }
  .row-opener-status {
    min-width: 0;
    padding: var(--space-1) 10px var(--space-2);
  }
  .row-opener-status :global(.opener-feedback) {
    display: flex;
    min-width: 0;
    max-width: 100%;
  }
  /* Compact 24 × 24 icon button drawn over the end of the row beside the pick box so no text reflows (R9). */
  .row-trash-wrap {
    position: absolute;
    right: calc(10px + 24px + var(--space-2));
    top: 50%;
    transform: translateY(-50%);
    z-index: 1;
    display: inline-flex;
    opacity: 0;
  }
  .media-row:hover .row-trash-wrap,
  .media-row:focus-within .row-trash-wrap,
  .media-row.selected .row-trash-wrap {
    opacity: 1;
  }
  /* While the trash button shows, the name and its line end before it (ellipsis), so the
     button never sits on top of letters (owner, 20 Dec). Only the text box narrows; the
     row's height and the pick box do not move. */
  .media-row:has(.row-trash-wrap):hover .media-copy,
  .media-row:has(.row-trash-wrap):focus-within .media-copy,
  .media-row.selected:has(.row-trash-wrap) .media-copy {
    padding-right: calc(var(--control-h-compact) + var(--space-2));
  }
  .row-trash {
    width: var(--control-h-compact);
    height: var(--control-h-compact);
    background: var(--panel);
    cursor: pointer;
  }
  .media-row:hover .row-trash {
    background: var(--row-hover);
  }
  .media-row.selected .row-trash {
    background: var(--row-selected);
  }
  .row-trash:hover:not(:disabled) {
    background: var(--danger-hover-bg);
    color: var(--text);
  }
  .row-trash-error {
    margin: var(--space-1) 0 var(--space-2);
  }
  .row-trash-error :global(.inline-message) {
    flex-wrap: wrap;
    font-size: var(--text-sm);
    gap: var(--space-2);
  }
  .row-trash-details {
    margin: var(--space-1) 0 0;
    padding: var(--space-2) var(--space-3);
    border: 1px solid var(--border);
    border-radius: var(--radius);
    background: var(--recess);
    color: var(--secondary);
    font-family: ui-monospace, SFMono-Regular, Menlo, monospace;
    font-size: var(--text-sm);
    white-space: pre-wrap;
    overflow-wrap: anywhere;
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
  /* Keep Compare (or its hint) in column 1 when offered and the More icon button flush right in
     column 2, matching MediaQueue's foot. The count line spans both columns under Compare or its
     hint, and shares row 1 beside More while Compare is open. */
  .compare-bar {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  .compare-bar :global(.more-menu) {
    grid-column: 2;
    justify-self: end;
  }
  .compare-bar .button {
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .compare-bar .compare-hint {
    grid-column: 1;
    grid-row: 1;
    align-self: center;
    min-width: 0;
    color: var(--secondary);
    font-size: var(--text-md);
    overflow-wrap: anywhere;
  }
  .compare-bar span:not(.compare-hint) {
    grid-column: 1 / -1;
    min-width: 0;
    color: var(--secondary);
    font-size: var(--text-md);
  }
  .compare-bar:not(.comparing) {
    align-items: center;
  }
  .compare-bar:not(.comparing) :global(.more-menu) {
    grid-row: 1;
  }
  .compare-bar.compare-active span:not(.compare-hint) {
    grid-column: 1;
    grid-row: 1;
    overflow-wrap: anywhere;
  }
  .compare-pick-note {
    margin: 0;
    padding: var(--space-2) var(--space-6) 0;
    color: var(--secondary);
    font-size: var(--text-sm);
    line-height: 1.35;
  }
</style>
