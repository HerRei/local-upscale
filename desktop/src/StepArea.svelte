<script lang="ts">
  import { PAINT_CLOSED } from './lib/maskPaint';
  /* The line `Area` in the popover of a ticked row: the whole photo, or a painted part of it. */
  /** The open photo has paint for this step. */
  export let painted = false;
  /** The painted area was inverted (`Everything but the paint`, W-26). */
  export let inverted = false;
  /** A photo is open: painting needs one. */
  export let photoOpen = true;
  /** The open photo is the one a running job is processing: it takes no paint now. */
  export let paintClosed = false;
  export let paint: () => void;
  /** Takes the paint off: the step works on the whole photo again. */
  export let whole: () => void;
</script>

<div class="step-area">
  <span class="area-key">Area</span>
  <span class="area-value">
    {painted ? (inverted ? 'Everything but the paint' : 'Painted') : 'Whole photo'}
  </span>
  <span class="area-links">
    {#if painted}
      <button
        type="button"
        class="link-button"
        title="Change the painted area"
        disabled={!photoOpen || paintClosed}
        on:click={paint}
      >
        Change
      </button><span class="area-sep" aria-hidden="true">·</span><button
        type="button"
        class="link-button"
        title="Remove the area: the step works on the whole photo again"
        disabled={!photoOpen}
        on:click={whole}
      >
        Whole photo
      </button>
    {:else}
      <button
        type="button"
        class="link-button"
        title={paintClosed
          ? PAINT_CLOSED
          : photoOpen
            ? 'Paint where this step should work'
            : 'Open a photo first.'}
        disabled={!photoOpen || paintClosed}
        on:click={paint}
      >
        Paint…
      </button>
    {/if}
  </span>
</div>
