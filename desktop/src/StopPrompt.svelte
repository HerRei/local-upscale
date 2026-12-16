<script lang="ts">
  import { t } from './lib/i18n';
  import { modal } from './lib/modal';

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

<!-- svelte-ignore a11y_no_static_element_interactions a11y_click_events_have_key_events -->
<div
  class="modal-backdrop"
  role="presentation"
  on:click={(event) => {
    if (event.target === event.currentTarget) onClose();
  }}
>
  <div
    class="modal stop-modal"
    role="dialog"
    aria-modal="true"
    aria-labelledby="stop-modal-title"
    tabindex="-1"
    use:modal={onClose}
  >
    <h2 id="stop-modal-title">{$t('stopPrompt.title', { name: stopPrompt.fileName })}</h2>
    <p class="modal-message">{stopPromptBody}</p>
    <label class="stop-dont-ask">
      <input type="checkbox" bind:checked={stopDontAskAgain} />
      <span>{$t('stopPrompt.dontAskAgain')}</span>
    </label>
    <div class="modal-actions">
      <button type="button" class="button" on:click={() => void onConfirm(false)}
        >{$t('settings.general.stoppedJob.discard')}</button
      >
      <button
        type="button"
        class="button primary"
        data-autofocus
        on:click={() => void onConfirm(true)}>{$t('stopPrompt.keepFinishedPart')}</button
      >
    </div>
  </div>
</div>
