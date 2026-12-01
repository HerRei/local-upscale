<script lang="ts">
  /* The line `Area` in the popover of a ticked row: the whole photo, or a painted part of it. */
  /** The open photo has paint for this step. */
  export let painted = false;
  /** A photo is open: painting needs one. */
  export let photoOpen = true;
  export let paint: () => void;
  /** Takes the paint off: the step works on the whole photo again. */
  export let whole: () => void;
</script>

<div class="step-area">
  <span class="area-key">Area</span>
  <span class="area-value">{painted ? 'Painted' : 'Whole photo'}</span>
  <span class="area-links">
    {#if painted}
      <button
        type="button"
        class="link-button"
        title="Change the painted area"
        disabled={!photoOpen}
        on:click={paint}>Change</button
      ><span class="area-sep" aria-hidden="true">·</span><button
        type="button"
        class="link-button"
        title="Remove the area: the step works on the whole photo again"
        disabled={!photoOpen}
        on:click={whole}>Whole photo</button
      >
    {:else}
      <button
        type="button"
        class="link-button"
        title={photoOpen ? 'Paint where this step should work' : 'Open a photo first.'}
        disabled={!photoOpen}
        on:click={paint}>Paint…</button
      >
    {/if}
  </span>
</div>
