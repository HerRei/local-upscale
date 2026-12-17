<script lang="ts">
  import { t } from './lib/i18n';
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
  <span class="area-key">{$t('paint.stepArea.label')}</span>
  <span class="area-value">
    {painted
      ? inverted
        ? $t('paint.stepArea.inverted')
        : $t('paint.stepArea.painted')
      : $t('paint.stepArea.wholePhoto')}
  </span>
  <span class="area-links">
    {#if painted}
      <button
        type="button"
        class="link-button"
        title={$t('paint.stepArea.changeTitle')}
        disabled={!photoOpen || paintClosed}
        on:click={paint}
      >
        {$t('paint.stepArea.change')}
      </button><span class="area-sep" aria-hidden="true">·</span><button
        type="button"
        class="link-button"
        title={$t('paint.stepArea.wholeTitle')}
        disabled={!photoOpen}
        on:click={whole}
      >
        {$t('paint.stepArea.wholePhoto')}
      </button>
    {:else}
      <button
        type="button"
        class="link-button"
        title={paintClosed
          ? $t('paint.closed')
          : photoOpen
            ? $t('paint.stepArea.paintTitle')
            : $t('modelLibrary.tryOn.openPhotoFirst')}
        disabled={!photoOpen || paintClosed}
        on:click={paint}
      >
        {$t('paint.stepArea.paintEllipsis')}
      </button>
    {/if}
  </span>
</div>
