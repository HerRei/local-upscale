<script lang="ts">
  /*
   * The bar of what is painted (Dust & scratches, objects, the area of a step) over the viewer:
   * brush mode and size, Undo, Clear, what the target adds in its slot, the tip and Done. It
   * holds no paint of its own; the pane and the app keep the strokes.
   */
  import { onMount } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import { formatNumber, t } from './lib/i18n';
  import { brushModes, type BrushModeOption, type RepairStroke } from './lib/maskPaint';

  export let mode: RepairStroke['mode'];
  export let modes: readonly BrushModeOption[] | undefined = undefined;
  /** Brush width in source pixels. */
  export let size: number;
  export let limits: { min: number; max: number };
  export let canUndo = false;
  export let canClear = false;
  /** The Mac names ⌘ in the Undo title; other systems Ctrl. */
  export let mac = false;
  export let onMode: (mode: RepairStroke['mode']) => void;
  export let onSize: (size: number) => void;
  export let onUndo: () => void;
  export let onClear: () => void;
  export let onDone: () => void;
  /** The area of a step: swaps painted and unpainted. Without it the bar has no Invert. */
  export let onInvert: (() => void) | undefined = undefined;
  export let canInvert = true;
  /** Remove objects: ends painting and opens the preview on the painted place. */
  export let onPreview: (() => void) | undefined = undefined;
  export let previewBlocked = '';

  /** The target's name: the toolbar's accessible name and the tip's. */
  export let name: string;
  /** The tip behind the `?`. */
  export let tip: string;

  let paintButton: HTMLButtonElement | undefined;

  onMount(() => paintButton?.focus());

  $: activeModes = modes ?? brushModes({ kind: 'repair' }, mac, $t);

  function modeKey(event: KeyboardEvent): void {
    const step =
      event.key === 'ArrowRight' || event.key === 'ArrowDown'
        ? 1
        : event.key === 'ArrowLeft' || event.key === 'ArrowUp'
          ? -1
          : 0;
    if (!step) return;
    event.preventDefault();
    const at = Math.max(
      0,
      activeModes.findIndex((option) => option.mode === mode),
    );
    const next = activeModes[(at + step + activeModes.length) % activeModes.length];
    onMode(next.mode);
    const group = (event.currentTarget as HTMLElement).closest('[role="radiogroup"]');
    group?.querySelector<HTMLButtonElement>(`[data-mode="${next.mode}"]`)?.focus();
  }
</script>

<div
  class="paint-bar"
  role="toolbar"
  aria-label={name}
  tabindex="-1"
  on:pointerdown|stopPropagation
  on:wheel|stopPropagation
>
  <div class="seg-inline paint-mode" role="radiogroup" aria-label={$t('paint.bar.brushAria')}>
    {#each activeModes as option, index (option.mode)}
      {#if index === 0}
        <button
          bind:this={paintButton}
          type="button"
          role="radio"
          data-mode={option.mode}
          aria-checked={mode === option.mode}
          tabindex={mode === option.mode ? 0 : -1}
          class:active={mode === option.mode}
          title={option.title}
          on:keydown={modeKey}
          on:click={() => onMode(option.mode)}
        >
          {option.label}
        </button>
      {:else}
        <button
          type="button"
          role="radio"
          data-mode={option.mode}
          aria-checked={mode === option.mode}
          tabindex={mode === option.mode ? 0 : -1}
          class:active={mode === option.mode}
          title={option.title}
          on:keydown={modeKey}
          on:click={() => onMode(option.mode)}
        >
          {option.label}
        </button>
      {/if}
    {/each}
  </div>
  <span class="paint-size">
    <input
      type="range"
      aria-label={$t('paint.bar.brushSizeAria')}
      title={$t('paint.bar.brushSizeTitle')}
      min={limits.min}
      max={limits.max}
      step="0.1"
      value={size}
      on:input={(event) => onSize(Number(event.currentTarget.value))}
    />
    <span class="paint-size-text">{formatNumber(Math.round(size), { useGrouping: false })} px</span>
  </span>
  <button
    type="button"
    class="paint-action"
    title={mac ? $t('paint.bar.undoTitleMac') : $t('paint.bar.undoTitleOther')}
    disabled={!canUndo}
    on:click={onUndo}
  >
    {$t('paint.bar.undo')}
  </button>
  <button
    type="button"
    class="paint-action"
    title={$t('paint.bar.clearTitle')}
    disabled={!canClear}
    on:click={onClear}
  >
    {$t('shell.media.clear')}
  </button>
  {#if onInvert}
    <button
      type="button"
      class="paint-action"
      title={$t('paint.bar.invertTitle')}
      disabled={!canInvert}
      on:click={onInvert}
    >
      {$t('paint.bar.invert')}
    </button>
  {/if}
  <span class="paint-slot"><slot /></span>
  {#if onPreview}
    <button
      type="button"
      class="paint-action"
      disabled={Boolean(previewBlocked)}
      title={previewBlocked || $t('paint.bar.previewTitle')}
      on:click={onPreview}
    >
      {$t('statusBar.preview')}
    </button>
  {/if}
  <span class="paint-tail">
    <HelpTip label={name} text={tip} />
    <button
      type="button"
      class="button primary compact paint-done"
      title={$t('paint.bar.doneTitle')}
      on:click={onDone}
    >
      {$t('settings.footer.done')}
    </button>
  </span>
</div>
