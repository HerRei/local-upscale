<script lang="ts">
  import Dialog from './Dialog.svelte';

  export let onClose: () => void;
  export let onDiscard: () => Promise<void> | void;
  export let onReview: () => void;
</script>

<Dialog titleId="crash-title" {onClose}>
  <h2 id="crash-title">LocalSR quit unexpectedly last time.</h2>
  <p>
    A crash report is stored on this computer. Review it before choosing whether to open an issue.
  </p>
  <div class="modal-actions">
    <button class="button" on:click={onDiscard}>Don't send</button>
    <button class="button primary" on:click={onReview}>Review report…</button>
  </div>
</Dialog>
