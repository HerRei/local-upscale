<script lang="ts">
  import { tick } from 'svelte';
  import { referenceNote, referenceToolTip } from './lib/editReferences';
  import { PAINT_CLOSED } from './lib/maskPaint';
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
  $: hasFoot = hasMask || hasReferences;
  $: hasRoom = limit > 0 && references.length < limit;
  $: shelfOpen = hasReferences && (references.length > 0 || (dropCount > 0 && hasRoom));
  $: note = hasReferences ? referenceNote(references, limit) : null;
  $: refDisabled = locked || limit <= 0 || references.length >= limit;
  $: refTitle = referenceToolTip(model, references, limit);
  $: maskTitle = painting
    ? 'Finish painting · Esc'
    : !photo
      ? 'Open a photo first.'
      : batchCount > 1 && paintedCount > 0
        ? `Painted on ${paintedCount} of ${batchCount} photos. Each of those changes only inside its paint; the others are edited whole.`
        : masked
          ? 'Change the mask'
          : 'Paint where the edit applies';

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
    aria-label="What to change"
    rows="4"
    maxlength="4000"
    placeholder="Replace the background with a sunset beach. Keep the person and their clothing unchanged."
    bind:value
    on:input={syncPromptHeight}></textarea>
  {#if shelfOpen}
    <ul bind:this={shelfEl} class="composer-shelf" aria-label="Images for this edit">
      <li
        class="ref-tile"
        class:stack={several}
        title={several
          ? 'image 1 · each selected photo in turn'
          : 'image 1 · the photo being edited'}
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
              ? `image ${number} · ${ref.name} · ${ref.width} × ${ref.height}`
              : `image ${number} · ${ref.name}`}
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
            <img src={ref.preview_data_url} alt={`image ${number}, ${ref.name}`} />
          {/if}
          {#if !locked}
            <button
              type="button"
              class="ref-remove"
              aria-label={`Remove image ${number}, ${ref.name}`}
              title="Remove"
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
            title={`Add image ${references.length + 2}`}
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
            ? `Drop to add ${dropCount} references`
            : `Drop to add as image ${references.length + 2}`}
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
      {#if hasMask}
        {#if masked}
          <button
            type="button"
            class="composer-tool painted"
            data-paints="edit"
            aria-pressed={painting}
            disabled={locked || paintClosed || !photo}
            title={paintClosed ? PAINT_CLOSED : maskTitle}
            on:click={paintMask}
            on:pointerenter={() => showMask(true)}
            on:pointerleave={() => showMask(false)}
            on:focusin={(event) => {
              if (event.currentTarget.matches(':focus-visible')) showMask(true);
            }}
            on:focusout={() => showMask(false)}
          >
            <span class="area-mark" aria-hidden="true"></span><span>Painted area</span>
          </button>
          {#if !locked}
            <button
              type="button"
              class="composer-tool icon"
              aria-label="Clear the mask"
              title="Clear the mask: the edit covers the whole photo again"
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
            disabled={locked || paintClosed || !photo}
            title={paintClosed ? PAINT_CLOSED : maskTitle}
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
            </svg><span>Paint mask…</span>
          </button>
        {/if}
      {/if}
      <span class="gap" aria-hidden="true"></span>
      {#if hasReferences}
        <button
          bind:this={referenceButton}
          type="button"
          class="composer-tool"
          aria-label="Add reference image"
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
          </svg><span>Reference</span>
        </button>
      {/if}
    </div>
  {/if}
</div>
