<script lang="ts">
  /*
   * Edit › Mode = Expand in the Enhance panel: the Expand · Labs head, Shape, the new size as two
   * number fields with Clear, one note when something does not apply, and Expand's own optional
   * prompt. The frame and handles are on the viewer; the sides live in the store.
   */
  import { onDestroy } from 'svelte';
  import EditComposer from './EditComposer.svelte';
  import HelpTip from './HelpTip.svelte';
  import { formatNumber, t } from './lib/i18n';
  import {
    applyShape,
    fieldRange,
    isEmpty,
    newSize,
    NO_SIDES,
    setField,
    SHAPES,
    shapeTooLarge,
    tooSmall as photoTooSmall,
    type Shape,
    type Sides,
  } from './lib/expand';

  /** The open photo, or undefined when none is (the controls are off). */
  export let media: { width: number; height: number } | undefined;
  export let sides: Sides;
  export let shape: Shape;
  export let prompt: string;
  /** The add-on is not downloaded: the tip says what the first expand downloads. */
  export let downloadSize = '';
  /** Settings are locked (a start is being sent, models move…). */
  export let locked = false;
  /** The open photo is the one a running job works on. */
  export let closed = false;
  /** The open photo has a painted edit mask (kept for Change; the engine refuses both together). */
  export let masked = false;
  /** References attached in Change mode: kept for Change, not sent. */
  export let referenceCount = 0;
  export let onShape: (shape: Shape, sides: Sides) => void;
  export let onSides: (sides: Sides) => void;
  export let clearMask: () => void = () => {};

  $: photo = media ?? { width: 0, height: 0 };
  $: off = locked || closed || !media;
  $: size = newSize(photo, sides);
  // The new size is announced politely, once the numbers have stopped changing for a moment.
  const ANNOUNCE_AFTER_MS = 400;
  let announced = '';
  let announceTimer: ReturnType<typeof setTimeout> | undefined;
  const first = newSize(media ?? { width: 0, height: 0 }, sides);
  let lastAnnounced = `${first.width}×${first.height}`;
  $: {
    const current = `${size.width}×${size.height}`;
    if (current !== lastAnnounced) {
      lastAnnounced = current;
      clearTimeout(announceTimer);
      const text = $t('expand.status.newSize', {
        width: formatNumber(size.width),
        height: formatNumber(size.height),
      });
      announceTimer = setTimeout(() => (announced = text), ANNOUNCE_AFTER_MS);
    }
  }
  onDestroy(() => clearTimeout(announceTimer));
  $: widthRange = fieldRange(photo, 'width');
  $: heightRange = fieldRange(photo, 'height');
  $: tooSmall =
    Boolean(media) &&
    (photoTooSmall(photo) || (widthRange.max <= photo.width && heightRange.max <= photo.height));
  $: sizeOff = off || tooSmall;
  $: shapeLabel = (id: Shape): string =>
    id === 'free'
      ? $t('expand.bar.shape.free')
      : id === 'original'
        ? $t('expand.bar.shape.original')
        : id;
  // One note at a time: the photo is being processed, then a painted mask, then references.
  $: note = closed
    ? { text: $t('edit.composer.expand.closedTitle'), action: '' }
    : tooSmall
      ? { text: $t('expand.panel.tooSmall'), action: '' }
      : masked
        ? { text: $t('expand.panel.maskBlocks'), action: $t('edit.composer.clearMaskAria') }
        : referenceCount > 0
          ? { text: $t('edit.composer.expand.noReferences'), action: '' }
          : null;

  function commitField(axis: 'width' | 'height', event: Event): void {
    const input = event.currentTarget as HTMLInputElement;
    const value = Number(input.value);
    if (!media || !Number.isFinite(value)) {
      input.value = String(axis === 'width' ? size.width : size.height);
      return;
    }
    const next = setField(media, sides, axis, value, shape);
    const nextSize = newSize(media, next);
    onSides(next);
    input.value = String(axis === 'width' ? nextSize.width : nextSize.height);
  }

  function fieldKey(axis: 'width' | 'height', event: KeyboardEvent): void {
    const input = event.currentTarget as HTMLInputElement;
    if (event.key === 'Enter') commitField(axis, event);
    if (event.key === 'Escape') {
      // Puts the value back; nothing else listens for Esc here.
      event.stopPropagation();
      input.value = String(axis === 'width' ? size.width : size.height);
    }
  }

  $: tip = [
    $t('expand.tip.how'),
    [
      $t('expand.tip.quality'),
      downloadSize ? $t('expand.tip.download', { size: downloadSize }) : '',
    ]
      .filter(Boolean)
      .join(' '),
    $t('expand.tip.shortcuts'),
  ].join('\n\n');
</script>

<div class="panel-head eyebrow-row">
  <span class="panel-head-key">
    <span class="panel-head-title">{$t('expand.bar.name')}</span><span class="fix-tag">
      {$t('common.labs')}
    </span><HelpTip label={$t('expand.bar.name')} text={tip} />
  </span>
</div>
<div class="panel-row expand-row">
  <div class="panel-key">
    <label class="panel-label" for="expand-shape">{$t('expand.bar.shapeAria')}</label>
  </div>
  <div class="expand-control">
    <select
      id="expand-shape"
      class="expand-shape"
      value={shape}
      disabled={sizeOff}
      on:change={(event) => {
        if (!media) return;
        const next = event.currentTarget.value as Shape;
        onShape(next, next === 'free' ? sides : applyShape(media, sides, next));
      }}
    >
      {#each SHAPES as id (id)}
        {@const large = id !== 'free' && Boolean(media) && shapeTooLarge(photo, id)}
        <option
          value={id}
          disabled={large}
          title={large ? $t('expand.bar.shape.tooLargeTitle') : undefined}
        >
          {large ? $t('expand.bar.shape.tooLarge', { label: shapeLabel(id) }) : shapeLabel(id)}
        </option>
      {/each}
    </select>
  </div>
</div>
<div class="panel-row expand-row expand-size-row">
  <div class="panel-key">
    <span class="panel-label" id="expand-size-label">{$t('expand.panel.newSize')}</span>
  </div>
  <div class="expand-control" role="group" aria-labelledby="expand-size-label">
    <input
      class="expand-field"
      type="number"
      inputmode="numeric"
      aria-label={$t('expand.bar.widthAria')}
      title={$t('expand.bar.rangeTitle', { min: widthRange.min, max: widthRange.max })}
      min={widthRange.min}
      max={widthRange.max}
      value={size.width}
      disabled={sizeOff}
      on:change={(event) => commitField('width', event)}
      on:keydown={(event) => fieldKey('width', event)}
    />
    <span aria-hidden="true">×</span>
    <input
      class="expand-field"
      type="number"
      inputmode="numeric"
      aria-label={$t('expand.bar.heightAria')}
      title={$t('expand.bar.rangeTitle', { min: heightRange.min, max: heightRange.max })}
      min={heightRange.min}
      max={heightRange.max}
      value={size.height}
      disabled={sizeOff}
      on:change={(event) => commitField('height', event)}
      on:keydown={(event) => fieldKey('height', event)}
    />
    <button
      type="button"
      class="link-button expand-clear"
      title={$t('expand.bar.clearTitle')}
      disabled={off || isEmpty(sides)}
      on:click={() => onShape('free', NO_SIDES)}
    >
      {$t('expand.bar.clear')}
    </button>
  </div>
</div>
{#if note}
  <p class="composer-note expand-note">
    <span>{note.text}</span>
    {#if note.action}
      <button type="button" class="link-button" disabled={locked} on:click={clearMask}>
        {note.action}
      </button>
    {/if}
  </p>
{/if}
<div class="expand-prompt">
  <EditComposer
    bind:value={prompt}
    tools={false}
    {locked}
    promptKind="expand"
    ariaLabel={$t('expand.panel.promptAria')}
    placeholder={$t('edit.composer.expand.placeholder')}
  />
</div>

<div class="visually-hidden" role="status" aria-live="polite">{announced}</div>

<style>
  .expand-control {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: var(--space-1) var(--space-2);
    min-width: 0;
  }
  .expand-size-row {
    align-items: start;
  }
  .expand-size-row .panel-key {
    min-height: 34px;
  }
  .expand-shape {
    flex: 1;
    min-width: 0;
  }
  .expand-field {
    /* Five digits and the spin buttons (a 20,000 px panorama read "2000", GUI R2 C2-08);
       do not shrink under long Clear labels like German "Zurücksetzen". */
    flex: 0 0 auto;
    width: 6.8em;
    min-width: 0;
    padding: 0 var(--space-3);
    font-variant-numeric: tabular-nums;
  }
  .expand-clear {
    margin-left: auto;
    white-space: nowrap;
  }
  .expand-row + .expand-prompt,
  .expand-note + .expand-prompt {
    margin-top: var(--space-3);
  }
  .expand-note {
    padding: var(--space-2) 0 0;
  }
</style>
