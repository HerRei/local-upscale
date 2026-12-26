<script lang="ts">
  import { t } from './lib/i18n';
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
  <h2 id="stop-modal-title">{$t('stopPrompt.title', { name: stopPrompt.fileName })}</h2>
  <p class="modal-message">{stopPromptBody}</p>
  <p class="modal-message">{$t('stopPrompt.keepsRunning')}</p>
  <label class="stop-dont-ask">
    <input type="checkbox" bind:checked={stopDontAskAgain} />
    <span>{$t('stopPrompt.dontAskAgain')}</span>
  </label>
  <div class="modal-actions">
    <button type="button" class="button" on:click={() => void onConfirm(false)}>
      {$t('settings.general.stoppedJob.discard')}
    </button>
    <button
      type="button"
      class="button primary"
      data-autofocus
      on:click={() => void onConfirm(true)}
    >
      {$t('stopPrompt.keepFinishedPart')}
    </button>
  </div>
</Dialog>
