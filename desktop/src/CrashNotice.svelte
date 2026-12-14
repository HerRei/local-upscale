<script lang="ts">
  import { modal } from './lib/modal';

  export let onClose: () => void;
  export let onDiscard: () => Promise<void> | void;
  export let onReview: () => void;
</script>

<div class="modal-backdrop" role="presentation">
  <div
    class="modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="crash-title"
    tabindex="-1"
    use:modal={onClose}
  >
    <h2 id="crash-title">LocalSR quit unexpectedly last time.</h2>
    <p>
      A crash report is stored on this computer. Review it before choosing whether to open an issue.
    </p>
    <div class="modal-actions">
      <button class="button" on:click={onDiscard}>Don't send</button>
      <button class="button primary" on:click={onReview}>Review report…</button>
    </div>
  </div>
</div>
