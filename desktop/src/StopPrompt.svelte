<script lang="ts">
  import Dialog from './Dialog.svelte';

  export let stopPrompt: {
    scope: 'queue' | 'media';
    mediaId: string;
    jobId: string;
    fileName: string;
  };
  export let stopPromptBody: string;
  export let stopDontAskAgain: boolean;
  export let onClose: () => void;
  export let onConfirm: (keepPartial: boolean) => Promise<void> | void;
</script>

<Dialog dialogClass="stop-modal" titleId="stop-modal-title" {onClose}>
  <h2 id="stop-modal-title">Stop {stopPrompt.fileName}?</h2>
  <p class="modal-message">{stopPromptBody}</p>
  <label class="stop-dont-ask">
    <input type="checkbox" bind:checked={stopDontAskAgain} />
    <span>Don't ask again</span>
  </label>
  <div class="modal-actions">
    <button type="button" class="button" on:click={() => void onConfirm(false)}>Discard</button>
    <button
      type="button"
      class="button primary"
      data-autofocus
      on:click={() => void onConfirm(true)}>Keep finished part</button
    >
  </div>
</Dialog>
