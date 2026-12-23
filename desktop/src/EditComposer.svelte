<script lang="ts">
  import { tick } from 'svelte';
  import { referenceNote, referenceToolTip } from './lib/editReferences';
  import { formatNumber, t } from './lib/i18n';
  import { newSize } from './lib/expand';
  import {
    clearExpand,
    expandAvailable,
    expandOpenFor,
    expandSides,
    openExpand,
  } from './lib/expandStore';
  import type { EditModel, EditReference, MediaItem } from './lib/types';

  export let value: string;
  export let field: HTMLTextAreaElement | undefined = undefined;
  export let features: readonly string[] = [];
  export let model: EditModel | undefined = undefined;
  export let references: readonly EditReference[] = [];
  export let limit = 0;
  export let photo: MediaItem | undefined = undefined;
  export let several = false;
  export let batchCount = 0;
  export let paintedCount = 0;
  export let masked = false;
  export let painting = false;
  export let locked = false;
  /** Settings › Labs › Expand is on. */
  export let labsExpand = false;
  /** The photo is the one a running job works on: painting waits until that job is done. */
  export let paintClosed = false;
  export let dropCount = 0;
  export let dropping = false;
  export let paintMask: () => void = () => {};
  export let clearMask: () => void = () => {};
  export let showMask: (on: boolean) => void = () => {};
  export let addReferences: () => void = () => {};
  export let removeReferences: (ids: string[]) => void = () => {};

  let shelfEl: HTMLUListElement | undefined;
  let referenceButton: HTMLButtonElement | undefined;

  $: hasMask = features.includes('edit_mask');
  $: hasReferences = features.includes('edit_references');
  $: hasExpand = expandAvailable(features, labsExpand);
  $: expandSet = photo ? $expandSides[photo.id] : undefined;
  $: expandBarOpen = Boolean(photo && $expandOpenFor === photo.id);
  $: expandSize = photo && expandSet ? newSize(photo, expandSet) : null;
  $: expandTitle = expandBarOpen
    ? $t('edit.composer.expand.finishTitle')
    : !photo
      ? $t('modelLibrary.tryOn.openPhotoFirst')
      : several
        ? $t('edit.composer.expand.onePhotoTitle')
        : paintClosed
          ? $t('edit.composer.expand.closedTitle')
          : expandSet
            ? $t('edit.composer.expand.changeTitle')
            : $t('edit.composer.expand.title');
  $: hasFoot = hasMask || hasReferences || hasExpand;
  $: hasRoom = limit > 0 && references.length < limit;
  $: shelfOpen = hasReferences && (references.length > 0 || (dropCount > 0 && hasRoom));
  // Expand uses the photo only: attached references are named, with one way to drop them.
  $: expanding = hasExpand && (Boolean(expandSet) || expandBarOpen);
  $: note =
    hasReferences && expanding && references.length > 0
      ? {
          text: $t('edit.composer.expand.noReferences'),
          action: $t('edit.references.actionRemoveThem'),
          ids: references.map((ref) => ref.id),
        }
      : hasReferences
        ? referenceNote(references, limit, $t)
        : null;
  $: refDisabled = locked || limit <= 0 || references.length >= limit || expanding;
  $: refTitle = expanding
    ? $t('edit.composer.expand.referenceOffTitle')
    : referenceToolTip(model, references, limit, $t);
  $: maskTitle = painting
    ? $t('edit.composer.mask.finishTitle')
    : !photo
      ? $t('modelLibrary.tryOn.openPhotoFirst')
      : batchCount > 1 && paintedCount > 0
        ? $t('edit.composer.mask.batchPaintedTitle', { painted: paintedCount, batch: batchCount })
        : masked
          ? $t('edit.composer.mask.changeTitle')
          : $t('edit.composer.mask.paintTitle');

  function syncPromptHeight(): void {
    const el = field;
    if (!el) return;
    if (typeof CSS !== 'undefined' && CSS.supports?.('field-sizing', 'content')) {
      el.style.height = '';
      return;
    }
    const style = getComputedStyle(el);
    const lineHeight = parseFloat(style.lineHeight) || parseFloat(style.fontSize) * 1.45 || 17.4;
    const padding = (parseFloat(style.paddingTop) || 0) + (parseFloat(style.paddingBottom) || 0);
    const minHeight = Math.max(
      parseFloat(style.minHeight) || 0,
      Math.ceil(4 * lineHeight + padding),
    );
    const maxHeight = Math.ceil(12 * lineHeight + padding);
    el.style.height = 'auto';
    if (el.scrollHeight > 0) {
      el.style.height = `${Math.min(maxHeight, Math.max(minHeight, el.scrollHeight))}px`;
    } else {
      el.style.height = '';
    }
  }

  $: (value, field, void tick().then(syncPromptHeight));

  async function removeOne(index: number, id: string): Promise<void> {
    const remaining = references.length - 1;
    await Promise.resolve(removeReferences([id]));
    await tick();
    if (index < remaining) {
      const buttons = shelfEl?.querySelectorAll<HTMLButtonElement>('.ref-remove');
      buttons?.[index]?.focus();
    } else {
      referenceButton?.focus();
    }
  }

  function onRemoveKey(event: KeyboardEvent, index: number, id: string): void {
    if (event.key !== 'Delete' && event.key !== 'Backspace') return;
    event.preventDefault();
    void removeOne(index, id);
  }
</script>

<div class="composer" class:dropping={dropping && hasRoom}>
  <textarea
    bind:this={field}
    class="edit-prompt"
    aria-label={$t('enhance.panel.edit.whatToChange')}
    rows="4"
    maxlength="4000"
    placeholder={hasExpand && expandSet
      ? $t('edit.composer.expand.placeholder')
      : $t('edit.composer.placeholder')}
    bind:value
    on:input={syncPromptHeight}></textarea>
  {#if shelfOpen}
    <ul bind:this={shelfEl} class="composer-shelf" aria-label={$t('edit.composer.shelfAria')}>
      <li
        class="ref-tile"
        class:stack={several}
        title={several
          ? $t('edit.composer.sourceBatchTitle')
          : $t('edit.composer.sourceSingleTitle')}
      >
        <span class="slot-number" aria-hidden="true">1</span>
        {#if photo?.preview_data_url}
          <img src={photo.preview_data_url} alt="" />
        {/if}
      </li>
      <li class="shelf-rule" aria-hidden="true"></li>
      {#each references as ref, index (ref.id)}
        {@const number = index + 2}
        {@const isOver = index >= limit}
        {@const isFailed = ref.status === 'failed'}
        {@const isLoading = ref.status === 'pending'}
        <li
          class="ref-tile"
          class:over={isOver}
          class:failed={isFailed}
          class:loading={isLoading}
          title={isFailed
            ? ref.error
            : ref.width && ref.height
              ? $t('edit.composer.imageSlotTitleDims', {
                  number,
                  name: ref.name,
                  width: ref.width,
                  height: ref.height,
                })
              : $t('edit.composer.imageSlotTitle', { number, name: ref.name })}
        >
          <span class="slot-number" aria-hidden="true">{number}</span>
          {#if isFailed}
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path
                d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"
              /><path d="M12 9v4" /><path d="M12 17h.01" />
            </svg>
          {:else if ref.status === 'ready' && ref.preview_data_url}
            <img
              src={ref.preview_data_url}
              alt={$t('edit.composer.imageSlotAlt', { number, name: ref.name })}
            />
          {/if}
          {#if !locked}
            <button
              type="button"
              class="ref-remove"
              aria-label={$t('edit.composer.removeImageAria', { number, name: ref.name })}
              title={$t('settings.general.linuxMenu.remove')}
              on:click={() => void removeOne(index, ref.id)}
              on:keydown={(event) => onRemoveKey(event, index, ref.id)}
            >
              <svg
                width="10"
                height="10"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.4"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M18 6 6 18M6 6l12 12" />
              </svg>
            </button>
          {/if}
        </li>
      {/each}
      {#if hasRoom && !locked}
        <li aria-hidden="true">
          <button
            type="button"
            class="ref-slot"
            aria-hidden="true"
            tabindex="-1"
            title={$t('edit.composer.addImageTitle', { number: references.length + 2 })}
            on:click={addReferences}
          >
            <svg
              width="16"
              height="16"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="M12 5v14M5 12h14" />
            </svg>
          </button>
        </li>
      {/if}
      {#if dropCount > 0 && hasRoom}
        <li class="shelf-hint" aria-hidden="true">
          {dropCount > 1
            ? $t('edit.composer.dropMultiple', { count: dropCount })
            : $t('edit.composer.dropSingle', { number: references.length + 2 })}
        </li>
      {/if}
    </ul>
  {/if}
  {#if note}
    <p class="composer-note" role="status">
      <span>{note.text}</span>
      <button
        type="button"
        class="link-button"
        disabled={locked}
        on:click={() => removeReferences(note.ids)}
      >
        {note.action}
      </button>
    </p>
  {/if}
  {#if hasFoot}
    <div class="composer-foot">
      {#if hasMask && !expandSet}
        {#if masked}
          <button
            type="button"
            class="composer-tool painted"
            data-paints="edit"
            aria-pressed={painting}
            disabled={locked || paintClosed || !photo}
            title={paintClosed ? $t('paint.closed') : maskTitle}
            on:click={paintMask}
            on:pointerenter={() => showMask(true)}
            on:pointerleave={() => showMask(false)}
            on:focusin={(event) => {
              if (event.currentTarget.matches(':focus-visible')) showMask(true);
            }}
            on:focusout={() => showMask(false)}
          >
            <span class="area-mark" aria-hidden="true"></span><span>
              {$t('edit.composer.mask.paintedArea')}
            </span>
          </button>
          {#if !locked}
            <button
              type="button"
              class="composer-tool icon"
              aria-label={$t('edit.composer.clearMaskAria')}
              title={$t('edit.composer.clearMaskTitle')}
              disabled={!photo}
              on:click={clearMask}
            >
              <svg
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M18 6 6 18M6 6l12 12" />
              </svg>
            </button>
          {/if}
        {:else}
          <button
            type="button"
            class="composer-tool"
            data-paints="edit"
            aria-pressed={painting}
            disabled={locked || paintClosed || !photo || expandBarOpen}
            title={expandBarOpen
              ? $t('edit.composer.expand.maskOffTitle')
              : paintClosed
                ? $t('paint.closed')
                : maskTitle}
            on:click={paintMask}
          >
            <svg
              width="13"
              height="13"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              stroke-width="2"
              stroke-linecap="round"
              stroke-linejoin="round"
              aria-hidden="true"
            >
              <path d="m9.06 11.9 8.07-8.06a2.85 2.85 0 1 1 4.03 4.03l-8.06 8.08" /><path
                d="M7.07 14.94c-1.66 0-3 1.35-3 3.02 0 1.33-2.5 1.52-2 2.02 1.08 1.1 2.49 2.02 4 2.02 2.2 0 4-1.8 4-4.04a3.01 3.01 0 0 0-3-3.02z"
              />
            </svg><span>{$t('edit.composer.mask.paintLabel')}</span>
          </button>
        {/if}
      {/if}
      {#if hasExpand && !masked && photo}
        {#if expandSet && expandSize}
          <button
            type="button"
            class="composer-tool painted"
            aria-pressed={expandBarOpen}
            disabled={paintClosed || several}
            title={expandTitle}
            aria-label={$t('edit.composer.expand.setAria', {
              width: formatNumber(expandSize.width, { useGrouping: false }),
              height: formatNumber(expandSize.height, { useGrouping: false }),
            })}
            on:click={() => openExpand(photo.id)}
          >
            <span aria-hidden="true">⤢</span><span class="expand-chip-size">
              {$t('edit.composer.expand.setLabel', {
                width: formatNumber(expandSize.width, { useGrouping: false }),
                height: formatNumber(expandSize.height, { useGrouping: false }),
              })}
            </span>
          </button>
          {#if !locked}
            <button
              type="button"
              class="composer-tool icon"
              aria-label={$t('edit.composer.expand.clearAria')}
              title={$t('edit.composer.expand.clearTitle')}
              on:click={() => clearExpand(photo.id)}
            >
              <svg
                width="12"
                height="12"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                stroke-width="2.2"
                stroke-linecap="round"
                stroke-linejoin="round"
                aria-hidden="true"
              >
                <path d="M18 6 6 18M6 6l12 12" />
              </svg>
            </button>
          {/if}
        {:else}
          <button
            type="button"
            class="composer-tool"
            aria-pressed={expandBarOpen}
            disabled={locked || paintClosed || several}
            title={expandTitle}
            on:click={() => openExpand(photo.id)}
          >
            <span aria-hidden="true">⤢</span><span>{$t('edit.composer.expand.label')}</span>
          </button>
        {/if}
      {/if}
      <span class="gap" aria-hidden="true"></span>
      {#if hasReferences}
        <button
          bind:this={referenceButton}
          type="button"
          class="composer-tool"
          aria-label={$t('edit.composer.addReferenceAria')}
          title={refTitle}
          disabled={refDisabled}
          on:click={addReferences}
        >
          <svg
            width="12"
            height="12"
            viewBox="0 0 24 24"
            fill="none"
            stroke="currentColor"
            stroke-width="2.2"
            stroke-linecap="round"
            stroke-linejoin="round"
            aria-hidden="true"
          >
            <path d="M12 5v14M5 12h14" />
          </svg><span>{$t('benchmark.tasks.reference')}</span>
        </button>
      {/if}
    </div>
  {/if}
</div>
