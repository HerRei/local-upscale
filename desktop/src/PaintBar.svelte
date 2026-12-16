<script lang="ts">
  /*
   * The bar of what is painted (Dust & scratches, objects, the area of a step) over the viewer:
   * brush mode and size, Undo, Clear, what the target adds in its slot, the tip and Done. It
   * holds no paint of its own; the pane and the app keep the strokes.
   */
  import { onMount } from 'svelte';
  import HelpTip from './HelpTip.svelte';
  import { brushModes, type BrushModeOption, type RepairStroke } from './lib/maskPaint';

  export let mode: RepairStroke['mode'];
  export let modes: readonly BrushModeOption[] = brushModes({ kind: 'repair' });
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
      modes.findIndex((option) => option.mode === mode),
    );
    const next = modes[(at + step + modes.length) % modes.length];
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
  <div class="seg-inline paint-mode" role="radiogroup" aria-label="Brush">
    {#each modes as option, index (option.mode)}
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
      aria-label="Brush size"
      title="Brush size · [ and ]"
      min={limits.min}
      max={limits.max}
      step="0.1"
      value={size}
      on:input={(event) => onSize(Number(event.currentTarget.value))}
    />
    <span class="paint-size-text">{Math.round(size)} px</span>
  </span>
  <button
    type="button"
    class="paint-action"
    title={mac ? 'Undo · ⌘Z' : 'Undo · Ctrl+Z'}
    disabled={!canUndo}
    on:click={onUndo}
  >
    Undo
  </button>
  <button
    type="button"
    class="paint-action"
    title="Take your paint off this photo"
    disabled={!canClear}
    on:click={onClear}
  >
    Clear
  </button>
  {#if onInvert}
    <button
      type="button"
      class="paint-action"
      title="Swap painted and unpainted"
      disabled={!canInvert}
      on:click={onInvert}
    >
      Invert
    </button>
  {/if}
  <span class="paint-slot"><slot /></span>
  {#if onPreview}
    <button
      type="button"
      class="paint-action"
      disabled={Boolean(previewBlocked)}
      title={previewBlocked || 'Ends painting and shows the fill on the photo'}
      on:click={onPreview}
    >
      Preview
    </button>
  {/if}
  <span class="paint-tail">
    <HelpTip label={name} text={tip} />
    <button
      type="button"
      class="button primary compact paint-done"
      title="Finish painting · Esc"
      on:click={onDone}
    >
      Done
    </button>
  </span>
</div>
