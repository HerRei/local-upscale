<script module lang="ts">
  import type { PatchArrow } from './lib/previewPatch';

  /** What the bar says between the chips and Show square (the rows of the spec's "Bar states"). */
  export type PatchBarState =
    /** Everything is done, or the photo is still loading: no text. */
    | { kind: 'idle' }
    /** A step runs. `text` is `4× · 3 s`. */
    | { kind: 'running'; text: string }
    /** The host waits for a click; `seconds` is 0 when no time is known, else shown as `about 5:20`. */
    | { kind: 'waiting'; seconds: number }
    /** A step's model is not downloaded; `size` is `30 MB`, or empty when not known. */
    | { kind: 'missing'; size: string }
    /** A step needs a file the panel has to give. */
    | { kind: 'needsFile'; name: string; openEnhance: boolean }
    | { kind: 'failed'; error: string }
    /** The panel's own line (`nothingToRunReason`). */
    | { kind: 'empty'; reason: string };

  export interface PatchBarCompare {
    /** `Noise model`, `Upscaler`, or `Plan`. */
    label: string;
    aName: string;
    bName: string;
    side: 'a' | 'b';
    /** B's picture is there for the square's place: `Use B` waits for it. */
    bReady: boolean;
    /** Accessible name of the A/B switch (`Compare models` or `Compare plans`). */
    groupLabel?: string;
    /** `title` on A when marked (`not complete`), empty when complete or running. */
    aMark?: string;
    /** `title` on B when marked (`not complete`), empty when complete or running. */
    bMark?: string;
    /** `title` on `Use B` when ready. */
    useTitle?: string;
    /** `title` on `Keep A`. */
    keepTitle?: string;
    /** Error message from `Use B` (not the refusal), shown in the row's state place. */
    error?: string;
    /** Sentence appended to the bar's `?` tip. */
    tip?: string;
  }
</script>

<script lang="ts">
  /*
   * The bar of the preview on the photo, docked at the top of the viewer where the paint bar of
   * Dust & scratches sits. It holds no state of its own: the chips, the state and the
   * comparison come in as props, and every press goes out as a callback. The close control is
   * at the right end of the first row in every state.
   */
  import HelpTip from './HelpTip.svelte';
  import StepChips from './StepChips.svelte';
  import { formatEta } from './lib/eta-display';
  import type { StepChip } from './lib/jobSteps';

  export let chips: StepChip[] = [];
  export let state: PatchBarState = { kind: 'idle' };
  /** The square's picture is older than the settings. */
  export let outOfDate = false;
  /** No edge of the frame is in view. */
  export let insideSquare = false;
  /** Two models: the second row. */
  export let compare: PatchBarCompare | null = null;
  /** The row that opened the preview, on the Viewer page at 1024 px: `Noise` or `Upscaler`. */
  export let backTo = '';
  export let onPick: (id: string) => void = () => {};
  /** The percent the viewer zooms to for the result's own pixels, when the shown step is an upscale. */
  export let zoomTo: number | null = null;
  export let onZoomTo: () => void = () => {};
  export let onShowSquare: () => void = () => {};
  export let onMove: (key: PatchArrow, shift: boolean) => void = () => {};
  export let onUpdate: () => void = () => {};
  export let onDownload: () => void = () => {};
  export let onRetry: () => void = () => {};
  export let onOpenEnhance: () => void = () => {};
  export let onBack: () => void = () => {};
  export let onClose: () => void = () => {};
  export let onSide: (side: 'a' | 'b') => void = () => {};
  export let onUseB: () => void = () => {};
  export let onKeepA: () => void = () => {};

  const TIP =
    'The square shows this part of the photo after each step, made the way the job makes it. A model that redraws the picture, such as Kandinsky ImageSR, can come out slightly different on the whole photo. Click the photo to move the square. Showing picks the step; Original is the photo as it is, and holding M shows it for a moment. A step with a line through it cannot be shown on a part of a photo. Out of date means the square was made with earlier settings. Nothing is saved. The preview closes when you start the job, open another file or press Esc.';
  const ORIGINAL_TITLE = 'The photo as it is. Hold M to see it for a moment.';
  const ARROWS = ['ArrowLeft', 'ArrowRight', 'ArrowUp', 'ArrowDown'];

  $: shownChips = chips.map((chip) =>
    chip.id === 'original' && !chip.title ? { ...chip, title: ORIGINAL_TITLE } : chip,
  );
  $: tipText = compare?.tip ? `${TIP} ${compare.tip.trimStart()}` : TIP;

  let squareButton: HTMLButtonElement | undefined;

  /** Focuses `Show square` when a comparison ends by `Use B` or `Keep A`. */
  export function focusSquare(): void {
    squareButton?.focus();
  }

  /** The button goes away once the zoom is reached: focus goes on to Show square, not to the page. */
  function zoomed(event: MouseEvent): void {
    const focused = event.currentTarget === document.activeElement;
    onZoomTo();
    if (focused) squareButton?.focus();
  }

  function squareKey(event: KeyboardEvent): void {
    if (!ARROWS.includes(event.key)) return;
    event.preventDefault();
    event.stopPropagation();
    onMove(event.key as PatchArrow, event.shiftKey);
  }
</script>

<div
  class="patch-bar"
  role="group"
  aria-label="Preview on photo"
  on:pointerdown|stopPropagation
  on:wheel|stopPropagation
>
  <div class="patch-bar-line">
    {#if insideSquare}<span class="patch-bar-note">Inside the square</span>{/if}
    <StepChips
      chips={shownChips}
      label="Showing"
      ariaLabel="Step the preview shows"
      onSelect={onPick}
    />
    <span class="patch-bar-state" role="status">
      {#if state.kind === 'failed'}
        <span title={state.error || undefined}>Preview failed.</span>
        <button type="button" class="patch-link" on:click={onRetry}>Try again</button>
      {:else if state.kind === 'empty'}
        {state.reason}
      {:else if state.kind === 'needsFile'}
        {state.name} needs your file
        {#if state.openEnhance}
          <button type="button" class="patch-action" on:click={onOpenEnhance}>Open Enhance</button>
        {/if}
      {:else if state.kind === 'missing'}
        <button type="button" class="patch-action" on:click={onDownload}
          >{state.size ? `Download ${state.size} and preview` : 'Download and preview'}</button
        >
      {:else if state.kind === 'waiting'}
        {#if outOfDate}<span>Out of date</span>{/if}
        <button type="button" class="patch-action" on:click={onUpdate}
          >Update preview{formatEta(state.seconds)
            ? ` · about ${formatEta(state.seconds)}`
            : ''}</button
        >
      {:else if state.kind === 'running'}
        {#if outOfDate}<span>Out of date ·</span>{/if}
        <span class="patch-bar-running"
          ><span class="activity-dot" aria-hidden="true"></span>{state.text}</span
        >
      {:else if outOfDate}
        <span>Out of date</span>
      {/if}
    </span>
    <button
      type="button"
      class="patch-action patch-bar-square"
      bind:this={squareButton}
      title="Brings the square into view. Arrow keys move it."
      on:click={onShowSquare}
      on:keydown={squareKey}>Show square</button
    >
    {#if zoomTo !== null}
      <button
        type="button"
        class="patch-action"
        title="One pixel of this step's picture for each screen pixel"
        on:click={zoomed}>Zoom to {zoomTo}%</button
      >
    {/if}
    {#if backTo}
      <button type="button" class="patch-link patch-bar-back" on:click={onBack}
        >Back to {backTo}</button
      >
    {/if}
    <span class="patch-bar-end">
      <HelpTip label="Preview on photo" text={tipText} />
      <button
        type="button"
        class="patch-bar-close"
        aria-label="Close preview"
        title="Close (Esc)"
        on:click={onClose}>✕</button
      >
    </span>
  </div>
  {#if compare}
    <div class="patch-bar-compare">
      <div class="step-chips">
        <span class="step-chips-label patch-bar-compare-label">{compare.label}</span>
        <div
          class="step-chips-row"
          role="group"
          aria-label={compare.groupLabel ?? 'Compare models'}
          title="Press X to flip"
        >
          <button
            type="button"
            class="step-chip"
            aria-pressed={compare.side === 'a'}
            title={compare.aMark || undefined}
            on:click={() => onSide('a')}
          >
            {#if compare.side === 'a'}<span class="activity-dot" aria-hidden="true"></span>{/if}A {compare.aName}{#if compare.aMark}<span
                class="patch-bar-note">{' '}· not complete</span
              >{/if}
          </button>
          <button
            type="button"
            class="step-chip"
            aria-pressed={compare.side === 'b'}
            title={compare.bMark || undefined}
            on:click={() => onSide('b')}
          >
            {#if compare.side === 'b'}<span class="activity-dot" aria-hidden="true"></span>{/if}B {compare.bName}{#if compare.bMark}<span
                class="patch-bar-note">{' '}· not complete</span
              >{/if}
          </button>
        </div>
      </div>
      <span class="patch-bar-state" role={compare.error ? 'status' : undefined}>
        {#if compare.error}
          <span title={compare.error || undefined}>Could not use the suggestion.</span>
          <button type="button" class="patch-link" on:click={onUseB}>Try again</button>
        {/if}
        <button
          type="button"
          class="patch-action"
          disabled={!compare.bReady}
          title={!compare.bReady
            ? 'Available when both sides show their last step.'
            : compare.useTitle || undefined}
          on:click={onUseB}>Use B</button
        >
        <button
          type="button"
          class="patch-action"
          title={compare.keepTitle || undefined}
          on:click={onKeepA}>Keep A</button
        >
      </span>
    </div>
  {/if}
</div>
