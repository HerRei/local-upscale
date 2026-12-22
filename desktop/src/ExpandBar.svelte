<script lang="ts">
  /*
   * The bar of Expand mode over the viewer, in the paint bar's container: Labs tag, shape, the
   * new size as two number fields, Clear, the tip and Done. The sides live in the pane.
   */
  import { onMount } from 'svelte';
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
    type Shape,
    type Sides,
  } from './lib/expand';

  export let media: { width: number; height: number };
  export let sides: Sides;
  export let shape: Shape;
  /** The add-on is not downloaded: the tip says what the first expand downloads. */
  export let downloadSize = '';
  export let onShape: (shape: Shape, sides: Sides) => void;
  export let onSides: (sides: Sides) => void;
  export let onDone: () => void;

  let shapeSelect: HTMLSelectElement | undefined;
  onMount(() => shapeSelect?.focus());

  $: size = newSize(media, sides);
  $: widthRange = fieldRange(media, 'width');
  $: heightRange = fieldRange(media, 'height');
  $: shapeLabel = (id: Shape): string =>
    id === 'free'
      ? $t('expand.bar.shape.free')
      : id === 'original'
        ? $t('expand.bar.shape.original')
        : id;

  function commitField(axis: 'width' | 'height', event: Event): void {
    const input = event.currentTarget as HTMLInputElement;
    const value = Number(input.value);
    if (!Number.isFinite(value)) {
      input.value = String(axis === 'width' ? size.width : size.height);
      return;
    }
    onSides(setField(media, sides, axis, value, shape));
  }

  function fieldKey(axis: 'width' | 'height', event: KeyboardEvent): void {
    const input = event.currentTarget as HTMLInputElement;
    if (event.key === 'Enter') commitField(axis, event);
    if (event.key === 'Escape') {
      // Puts the value back and does not leave expand mode.
      event.stopPropagation();
      input.value = String(axis === 'width' ? size.width : size.height);
    }
  }

  function windowKey(event: KeyboardEvent): void {
    if (event.key !== 'Escape' || event.defaultPrevented) return;
    onDone();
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

<svelte:window on:keydown={windowKey} />

<div
  class="paint-bar expand-bar"
  role="toolbar"
  aria-label={$t('expand.bar.name')}
  tabindex="-1"
  on:pointerdown|stopPropagation
  on:wheel|stopPropagation
>
  <span class="fix-tag">{$t('common.labs')}</span>
  <select
    bind:this={shapeSelect}
    class="paint-fill"
    aria-label={$t('expand.bar.shapeAria')}
    value={shape}
    on:change={(event) => {
      const next = event.currentTarget.value as Shape;
      onShape(next, next === 'free' ? sides : applyShape(media, sides, next));
    }}
  >
    {#each SHAPES as id (id)}
      {@const large = id !== 'free' && shapeTooLarge(media, id)}
      <option
        value={id}
        disabled={large}
        title={large ? $t('expand.bar.shape.tooLargeTitle') : undefined}
      >
        {large ? $t('expand.bar.shape.tooLarge', { label: shapeLabel(id) }) : shapeLabel(id)}
      </option>
    {/each}
  </select>
  <input
    class="expand-field"
    type="number"
    inputmode="numeric"
    aria-label={$t('expand.bar.widthAria')}
    title={$t('expand.bar.rangeTitle', { min: widthRange.min, max: widthRange.max })}
    min={widthRange.min}
    max={widthRange.max}
    value={size.width}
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
    on:change={(event) => commitField('height', event)}
    on:keydown={(event) => fieldKey('height', event)}
  />
  <button
    type="button"
    class="paint-action"
    title={$t('expand.bar.clearTitle')}
    disabled={isEmpty(sides)}
    on:click={() => onShape('free', NO_SIDES)}
  >
    {$t('shell.media.clear')}
  </button>
  <span class="paint-tail">
    <HelpTip label={$t('expand.bar.name')} text={tip} />
    <button
      type="button"
      class="button primary compact paint-done"
      title={$t('expand.bar.doneTitle')}
      on:click={onDone}
    >
      {$t('settings.footer.done')}
    </button>
  </span>
</div>

<div class="visually-hidden" role="status" aria-live="polite">
  {$t('expand.status.newSize', {
    width: formatNumber(size.width),
    height: formatNumber(size.height),
  })}
</div>

<style>
  .expand-field {
    width: 5.5em;
    font-variant-numeric: tabular-nums;
  }
</style>
